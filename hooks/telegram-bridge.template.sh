#!/usr/bin/env bash
# Telegram bridge poll script — hardened P0/P1 + zero-token group pre-filter edition.
#
# Key guarantees:
#  - flock mutex around all pending.json / seen.json / ambient writes
#    (shared with warm-wait.sh and ack-batch.sh) to eliminate lost updates.
#  - Fresh timestamp (now_s) captured AFTER get-updates returns so landed_at,
#    reclaim windows, and warm.json heartbeat checks are never 25s stale.
#  - Per-(chat_id, message_thread_id) batch bucketing so an escalation in one
#    chat or forum topic never blocks direct replies in another.
#  - Cross-bot handoff support: extracts reply_to_text and reply_to_from_* so
#    replying to another bot's message and mentioning this bot passes full context.
#  - Zero-token group pre-filter + ambient ring buffer: unmentioned group
#    messages are recorded silently to ambient/<chat_id>[-t<tid>].jsonl without
#    waking the LLM, and attached as ambient_context when this bot IS mentioned.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

HELPER="$HOME/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py"
CONFIG_FILE="$HOME/workspace/telegram-bridge/config.json"
# 模板说明：把 YOUR_BOT_USERNAME 换成你自己 Bot 的用户名（不带 @），或在 config.json 中设置 bot_username。
BOT_USERNAME="YOUR_BOT_USERNAME"
REQUIRE_MENTION_DEFAULT="true"
AMBIENT_ENABLED="true"
AMBIENT_MAX=15
ACK_REACTIONS="true"
ACTIVATION_TOGGLE="false"
ALLOWED_UPDATES="message,callback_query,edited_message"
SKIP_BACKLOG_FIRST_RUN="true"

if [[ -s "$CONFIG_FILE" ]]; then
  cfg_bot="$(jq -r '.bot_username // empty' "$CONFIG_FILE" 2>/dev/null || true)"
  if [[ -n "$cfg_bot" ]]; then
    BOT_USERNAME="${cfg_bot#@}"
  fi
  cfg_req="$(jq -r 'if .group_prefilter.require_mention_default == false then "false" else "true" end' "$CONFIG_FILE" 2>/dev/null || printf 'true')"
  REQUIRE_MENTION_DEFAULT="$cfg_req"
  cfg_amb="$(jq -r 'if .group_prefilter.ambient_buffer_enabled == false then "false" else "true" end' "$CONFIG_FILE" 2>/dev/null || printf 'true')"
  AMBIENT_ENABLED="$cfg_amb"
  cfg_max="$(jq -r '.group_prefilter.ambient_buffer_max_entries // 15' "$CONFIG_FILE" 2>/dev/null || printf '15')"
  if [[ "$cfg_max" =~ ^[0-9]+$ ]] && (( cfg_max > 0 )); then
    AMBIENT_MAX="$cfg_max"
  fi
  ACK_REACTIONS="$(jq -r 'if .features.ack_reactions == false then "false" else "true" end' "$CONFIG_FILE" 2>/dev/null || printf 'true')"
  ACTIVATION_TOGGLE="$(jq -r 'if .features.activation_toggle == true then "true" else "false" end' "$CONFIG_FILE" 2>/dev/null || printf 'false')"
  cfg_upd="$(jq -r 'if (.polling.allowed_updates | type) == "array" and (.polling.allowed_updates | length) > 0 then (.polling.allowed_updates | join(",")) else empty end' "$CONFIG_FILE" 2>/dev/null || true)"
  if [[ -n "$cfg_upd" ]]; then
    ALLOWED_UPDATES="$cfg_upd"
  fi
fi

QUEUE_DIR="$HOME/workspace/telegram-bridge/queue"
AMBIENT_DIR="$HOME/workspace/telegram-bridge/ambient"
mkdir -p "$QUEUE_DIR" "$AMBIENT_DIR"
chmod 700 "$QUEUE_DIR" "$AMBIENT_DIR" 2>/dev/null || true
PENDING="$QUEUE_DIR/pending.json"
SEEN="$QUEUE_DIR/seen.json"
HEARTBEAT="$QUEUE_DIR/heartbeat.json"
LOCK_FILE="$QUEUE_DIR/.queue.lock"
WATCH_LOCK="$QUEUE_DIR/.watch.lock"

# Prevent overlapping getUpdates pollers (eliminates Telegram 409 Conflict).
exec 8>"$WATCH_LOCK"
if ! flock -n 8; then
  silent "poller already running"
fi
RECLAIM_SECS=600

for f in "$PENDING" "$SEEN"; do
  if [[ ! -s "$f" ]]; then printf '%s' '[]' > "$f.tmp.$$" && mv "$f.tmp.$$" "$f"; chmod 600 "$f" 2>/dev/null || true; fi
done

jq_write_locked() {
  local file="$1"; shift
  (
    flock -w 10 9
    local tmp="$file.tmp.$$"
    if jq "$@" "$file" > "$tmp" 2>/dev/null; then
      mv "$tmp" "$file"; chmod 600 "$file" 2>/dev/null || true
    else
      rm -f "$tmp"; exit 1
    fi
  ) 9>"$LOCK_FILE"
}

ambient_file_for() {
  local cid="$1" tid="$2"
  if [[ -n "$tid" && "$tid" != "null" ]]; then
    printf '%s/%s-t%s.jsonl' "$AMBIENT_DIR" "$cid" "$tid"
  else
    printf '%s/%s.jsonl' "$AMBIENT_DIR" "$cid"
  fi
}

append_ambient_locked() {
  local cid="$1" tid="$2" line="$3"
  local af
  af="$(ambient_file_for "$cid" "$tid")"
  (
    flock -w 10 9
    printf '%s\n' "$line" >> "$af"
    local tmp="$af.tmp.$$"
    tail -n "$AMBIENT_MAX" "$af" > "$tmp" 2>/dev/null && mv "$tmp" "$af" || rm -f "$tmp"
    chmod 600 "$af" 2>/dev/null || true
  ) 9>"$LOCK_FILE"
}

read_ambient_json() {
  local cid="$1" tid="$2"
  local af
  af="$(ambient_file_for "$cid" "$tid")"
  if [[ ! -s "$af" ]]; then
    printf '[]'
    return 0
  fi
  jq -s -c '.' "$af" 2>/dev/null || printf '[]'
}

group_requires_mention() {
  local cid="$1" tid="${2:-}"
  if [[ "$ACTIVATION_TOGGLE" == "true" ]]; then
    local st_file="$HOME/workspace/telegram-bridge/state/${cid}.json"
    if [[ -n "$tid" && "$tid" != "null" ]]; then
      st_file="$HOME/workspace/telegram-bridge/state/${cid}-t${tid}.json"
    fi
    if [[ -s "$st_file" ]]; then
      local ov
      ov="$(jq -r '.activation_override // empty' "$st_file" 2>/dev/null || true)"
      if [[ "$ov" == "always" ]]; then printf 'false'; return 0; fi
      if [[ "$ov" == "mention" ]]; then printf 'true'; return 0; fi
    fi
  fi
  if [[ -s "$CONFIG_FILE" ]]; then
    local val
    val="$(jq -r --arg cid "$cid" '
      if (.groups[$cid] | has("require_mention")) then
        (.groups[$cid].require_mention | tostring)
      else
        empty
      end
    ' "$CONFIG_FILE" 2>/dev/null || true)"
    if [[ "$val" == "true" || "$val" == "false" ]]; then
      printf '%s' "$val"
      return 0
    fi
  fi
  printf '%s' "$REQUIRE_MENTION_DEFAULT"
}

touch_heartbeat() {
  printf '{"ts": %s}' "$(date +%s)" > "$HEARTBEAT.tmp.$$" && mv "$HEARTBEAT.tmp.$$" "$HEARTBEAT"
  chmod 600 "$HEARTBEAT" 2>/dev/null || true
}

state="$(hook_state_get)"
offset="$(printf '%s' "$state" | jq -r '.offset // empty')"

args=(get-updates --timeout 25 --allowed-updates "$ALLOWED_UPDATES")
if [[ -n "$offset" ]]; then
  args+=(--offset "$offset")
fi

if ! raw="$(python3 "$HELPER" "${args[@]}" 2>/dev/null)"; then
  log "fetch_failed" '{}'
  silent "telegram fetch failed"
fi

# Refresh timestamp AFTER the up-to-25s long-poll completes.
now_s="$(date +%s)"

touch_heartbeat

count="$(printf '%s' "$raw" | jq -r '.result | length' 2>/dev/null || printf '0')"

if [[ "$count" != "0" ]]; then
# First-run backlog guard: when offset is empty on initial setup, advance the
# cursor past stale pre-install messages without waking Muse.
if [[ -z "$offset" && "$SKIP_BACKLOG_FIRST_RUN" == "true" ]]; then
  init_offset="$(printf '%s' "$raw" | jq -r '([.result[].update_id] | max) + 1')"
  init_state="$(printf '%s' "$state" | jq -c --argjson off "$init_offset" '.offset = $off')"
  hook_state_set "$init_state"
  log "first_run_backlog_skipped" "$(jq -cn --argjson n "$count" --argjson off "$init_offset" '{skipped: $n, offset: $off}')"
  silent "first-run backlog skipped"
fi
messages="$(printf '%s' "$raw" | jq -c '[.result[] | select(.message != null or .edited_message != null) | (.message // .edited_message) as $msg | (.edited_message != null) as $is_ed | {
  update_id: .update_id,
  tg_date: ($msg.date // null),
  is_edited: $is_ed,
  edit_date: ($msg.edit_date // null),
  message_id: $msg.message_id,
  chat_id: $msg.chat.id,
  message_thread_id: ($msg.message_thread_id // null),
  from_id: $msg.from.id,
  from_username: ($msg.from.username // ""),
  from_first_name: ($msg.from.first_name // ""),
  from_is_bot: ($msg.from.is_bot // false),
  mentions_bot: ($msg as $m | ((($m.text // "") + " " + ($m.caption // "")) | contains("@'"$BOT_USERNAME"'")) or ([($m.entities // [])[] | select(.type == "mention") | ($m.text // "")[.offset:(.offset + .length)]] + [($m.caption_entities // [])[] | select(.type == "mention") | ($m.caption // "")[.offset:(.offset + .length)]] | any(. == "@'"$BOT_USERNAME"'"))),
  reply_to_bot: (($msg.reply_to_message.from.username // "") == "'"$BOT_USERNAME"'"),
  reply_to_message_id: ($msg.reply_to_message.message_id // null),
  reply_to_from_username: ($msg.reply_to_message.from.username // ""),
  reply_to_from_first_name: ($msg.reply_to_message.from.first_name // ""),
  reply_to_is_bot: ($msg.reply_to_message.from.is_bot // false),
  reply_to_text: ($msg.reply_to_message.text // $msg.reply_to_message.caption // ""),
  media_group_id: ($msg.media_group_id // ""),
  text: ($msg.text // $msg.caption // ""),
  caption: ($msg.caption // ""),
  has_photo: ($msg.photo != null),
  photo_file_id: (if $msg.photo then ($msg.photo[-1].file_id) else "" end),
  photo_count: ($msg.photo // [] | length),
  media_kind: (if $msg.photo then "photo" elif $msg.voice then "voice" elif $msg.document then "document" elif $msg.video then "video" elif $msg.audio then "audio" elif $msg.sticker then "sticker" elif $msg.animation then "animation" elif $msg.video_note then "video_note" elif ($msg.text != null) then "text" elif ($msg.new_chat_members != null or $msg.left_chat_member != null or $msg.new_chat_title != null or $msg.pinned_message != null or $msg.migrate_from_chat_id != null or $msg.migrate_to_chat_id != null or $msg.group_chat_created != null or $msg.supergroup_chat_created != null or $msg.forum_topic_created != null or $msg.forum_topic_edited != null or $msg.forum_topic_closed != null or $msg.forum_topic_reopened != null or $msg.video_chat_started != null or $msg.video_chat_ended != null or $msg.video_chat_participants_invited != null or $msg.message_auto_delete_timer_changed != null or $msg.chat_owner_left != null or $msg.chat_owner_changed != null or $msg.proximity_alert_triggered != null) then "service" else "none" end),
  service_kind: (if $msg.new_chat_members then "new_chat_members" elif $msg.left_chat_member then "left_chat_member" elif $msg.new_chat_title then "new_chat_title" elif $msg.pinned_message then "pinned_message" elif $msg.migrate_from_chat_id then "migrate_from_chat_id" elif $msg.migrate_to_chat_id then "migrate_to_chat_id" elif $msg.group_chat_created then "group_chat_created" elif $msg.supergroup_chat_created then "supergroup_chat_created" elif ($msg.forum_topic_created != null or $msg.forum_topic_edited != null or $msg.forum_topic_closed != null or $msg.forum_topic_reopened != null or $msg.video_chat_started != null or $msg.video_chat_ended != null or $msg.video_chat_participants_invited != null or $msg.message_auto_delete_timer_changed != null or $msg.chat_owner_left != null or $msg.chat_owner_changed != null or $msg.proximity_alert_triggered != null) then "other" else "" end),
  new_chat_members: (($msg.new_chat_members // []) | map({id: .id, username: (.username // ""), first_name: (.first_name // ""), is_bot: (.is_bot // false)})),
  migrate_from_chat_id: ($msg.migrate_from_chat_id // null),
  migrate_to_chat_id: ($msg.migrate_to_chat_id // null),
  sticker_file_id: ($msg.sticker.file_id // ""),
  sticker_emoji: ($msg.sticker.emoji // ""),
  sticker_set_name: ($msg.sticker.set_name // ""),
  animation_file_id: ($msg.animation.file_id // ""),
  video_note_file_id: ($msg.video_note.file_id // ""),
  video_note_duration: ($msg.video_note.duration // 0),
  voice_file_id: ($msg.voice.file_id // ""),
  voice_duration: ($msg.voice.duration // 0),
  document_file_id: ($msg.document.file_id // ""),
  document_file_name: ($msg.document.file_name // ""),
  document_mime_type: ($msg.document.mime_type // ""),
  video_file_id: ($msg.video.file_id // ""),
  audio_file_id: ($msg.audio.file_id // ""),
  audio_duration: ($msg.audio.duration // 0),
  file_name: ($msg.document.file_name // $msg.audio.file_name // $msg.audio.title // "")
}]')"

callbacks="$(printf '%s' "$raw" | jq -c '[.result[] | select(.callback_query != null) | {
  update_id: .update_id,
  callback_id: .callback_query.id,
  from_id: .callback_query.from.id,
  from_username: (.callback_query.from.username // ""),
  from_first_name: (.callback_query.from.first_name // ""),
  chat_id: .callback_query.message.chat.id,
  message_thread_id: (.callback_query.message.message_thread_id // null),
  message_id: .callback_query.message.message_id,
  data: (.callback_query.data // "")
}]')"

# --- dedupe against seen.json under lock ---
seen_keys="$(
  (
    flock -w 10 9
    jq -r '.[].key' "$SEEN" 2>/dev/null | jq -R . | jq -s -c .
  ) 9>"$LOCK_FILE"
)"
new_messages="$(printf '%s' "$messages" | jq -c --argjson seen "$seen_keys" \
  '[.[] | select((((if .is_edited then "e:" + (.chat_id|tostring) + ":" + (.message_id|tostring) + ":" + ((.edit_date // .update_id)|tostring) else "m:" + (.chat_id|tostring) + ":" + (.message_id|tostring) end)) as $k | ($seen | index($k)) | not)) ]')"
new_callbacks="$(printf '%s' "$callbacks" | jq -c --argjson seen "$seen_keys" \
  '[.[] | select((("cb:" + .callback_id) as $k | ($seen | index($k)) | not)) ]')"
new_msg_keys="$(printf '%s' "$new_messages" | jq -c '[.[] | (if .is_edited then "e:" + (.chat_id|tostring) + ":" + (.message_id|tostring) + ":" + ((.edit_date // .update_id)|tostring) else "m:" + (.chat_id|tostring) + ":" + (.message_id|tostring) end)]')"
new_cb_keys="$(printf '%s' "$new_callbacks" | jq -c '[.[] | "cb:" + .callback_id]')"
all_new_keys="$(jq -cn --argjson a "$new_msg_keys" --argjson b "$new_cb_keys" '$a + $b')"
if [[ "$(printf '%s' "$all_new_keys" | jq -r 'length')" != "0" ]]; then
  jq_write_locked "$SEEN" --argjson keys "$all_new_keys" --argjson now "$now_s" \
    '. + [$keys[] | {key: ., ts: $now}] | sort_by(.ts) | .[-500:]'
fi

# --- zero-token group pre-filter + ambient ring buffer ---
# For group chats (chat_id < 0) where require_mention is enabled, messages that
# neither mention nor reply to this bot are appended to ambient/<chat>[-t<tid>].jsonl
# and NOT queued/woken (0 LLM tokens).
filtered_messages="[]"
if [[ "$(printf '%s' "$new_messages" | jq -r 'length')" != "0" ]]; then
  while IFS= read -r msg_line; do
    [[ -n "$msg_line" ]] || continue
    cid="$(printf '%s' "$msg_line" | jq -r '.chat_id')"
    tid="$(printf '%s' "$msg_line" | jq -r '.message_thread_id // ""')"
    is_group=0
    if [[ "$cid" == -* ]]; then is_group=1; fi

    keep=1
    if (( is_group == 1 )); then
      req_m="$(group_requires_mention "$cid" "$tid")"
      if [[ "$req_m" == "true" ]]; then
        m_bot="$(printf '%s' "$msg_line" | jq -r '.mentions_bot')"
        r_bot="$(printf '%s' "$msg_line" | jq -r '.reply_to_bot')"
        m_kind="$(printf '%s' "$msg_line" | jq -r '.media_kind')"
        m_text="$(printf '%s' "$msg_line" | jq -r '.text // ""')"
        is_act_cmd=0
        if [[ "$m_text" == "/activation"* && ( "$m_text" == *"@$BOT_USERNAME"* || "$m_text" != *"@"* ) ]]; then
          is_act_cmd=1
        fi
        if [[ "$m_bot" != "true" && "$r_bot" != "true" && "$m_kind" != "service" && "$is_act_cmd" != "1" ]]; then
          keep=0
        fi
      fi
    fi

    if (( keep == 1 )); then
      filtered_messages="$(jq -cn --argjson arr "$filtered_messages" --argjson item "$msg_line" '$arr + [$item]')"
    elif [[ "$AMBIENT_ENABLED" == "true" ]]; then
      amb_entry="$(printf '%s' "$msg_line" | jq -c --argjson ts "$now_s" '{
        ts: $ts,
        message_id: .message_id,
        from_id: .from_id,
        from_username: .from_username,
        from_first_name: .from_first_name,
        text: .text,
        reply_to_from_username: .reply_to_from_username,
        reply_to_text: (.reply_to_text[0:300])
      }')"
      append_ambient_locked "$cid" "$tid" "$amb_entry"
    fi
  done < <(printf '%s' "$new_messages" | jq -c '.[]')
fi
new_messages="$filtered_messages"

# Answer every NEW callback_query immediately before waking the worker.
cb_ids="$(printf '%s' "$new_callbacks" | jq -r '.[].callback_id')"
if [[ -n "$cb_ids" ]]; then
  flags_json=""
  while IFS= read -r cbid; do
    if [[ -z "$cbid" ]]; then
      continue
    fi
    if python3 "$HELPER" answer-callback --callback-query-id "$cbid" >/dev/null 2>&1; then
      flags_json+="true,"
    else
      log "callback_receipt_failed" "$(jq -cn --arg id "$cbid" '{callback_id: $id}')"
      flags_json+="false,"
    fi
  done <<< "$cb_ids"
  if [[ -n "$flags_json" ]]; then
    receipt_flags="[${flags_json%,}]"
    new_callbacks="$(printf '%s' "$new_callbacks" | jq -c --argjson flags "$receipt_flags" '[to_entries[] | .value + {receipt_done: ($flags[.key] // false)}]')"
  fi
fi

# --- land new batches bucketed by (chat_id, message_thread_id) BEFORE advancing offset ---
if [[ "$(printf '%s' "$new_messages" | jq -r 'length')" != "0" || "$(printf '%s' "$new_callbacks" | jq -r 'length')" != "0" ]]; then
  base_id="b$(date +%s%N)"
  new_batches="$(jq -cn --arg base "$base_id" --argjson ts "$now_s" \
    --argjson msgs "$new_messages" --argjson cbs "$new_callbacks" '
    (
      ($msgs | map({chat_id, message_thread_id})) +
      ($cbs  | map({chat_id, message_thread_id}))
    ) | unique_by([.chat_id, .message_thread_id]) | to_entries | map(
      .key as $idx | .value as $k |
      {
        batch_id: ($base + "_" + ($idx | tostring)),
        chat_id: $k.chat_id,
        message_thread_id: $k.message_thread_id,
        landed_at: $ts,
        woken_at: null,
        status: "queued",
        ambient_context: [],
        messages: [$msgs[] | select(.chat_id == $k.chat_id and .message_thread_id == $k.message_thread_id)],
        callbacks: [$cbs[] | select(.chat_id == $k.chat_id and .message_thread_id == $k.message_thread_id)]
      }
    )
  ')"

  # Attach ambient_context for group buckets when enabled
  if [[ "$AMBIENT_ENABLED" == "true" ]]; then
    enriched_batches="[]"
    while IFS= read -r b_line; do
      [[ -n "$b_line" ]] || continue
      bcid="$(printf '%s' "$b_line" | jq -r '.chat_id')"
      btid="$(printf '%s' "$b_line" | jq -r '.message_thread_id // ""')"
      if [[ "$bcid" == -* ]]; then
        amb_arr="$(read_ambient_json "$bcid" "$btid")"
        b_line="$(printf '%s' "$b_line" | jq -c --argjson amb "$amb_arr" '.ambient_context = $amb')"
      fi
      enriched_batches="$(jq -cn --argjson arr "$enriched_batches" --argjson item "$b_line" '$arr + [$item]')"
    done < <(printf '%s' "$new_batches" | jq -c '.[]')
    new_batches="$enriched_batches"
  fi

  jq_write_locked "$PENDING" --argjson bs "$new_batches" '. + $bs'
fi

# Light "typing..." in each (chat_id, message_thread_id) bucket. Best-effort only.
if [[ "$(printf '%s' "$new_messages" | jq -r 'length')" != "0" ]]; then
  while IFS=$'\t' read -r cid tid; do
    [[ -n "$cid" ]] || continue
    if [[ -n "$tid" && "$tid" != "null" ]]; then
      python3 "$HELPER" send-chat-action --chat-id "$cid" --message-thread-id "$tid" --action typing >/dev/null 2>&1 || true
    else
      python3 "$HELPER" send-chat-action --chat-id "$cid" --action typing >/dev/null 2>&1 || true
    fi
  done < <(printf '%s' "$new_messages" | jq -r 'unique_by([.chat_id, .message_thread_id])[] | "\(.chat_id)\t\(.message_thread_id // "")"')
  if [[ "$ACK_REACTIONS" == "true" ]]; then
    while IFS=$'	' read -r cid mid; do
      [[ -n "$cid" && -n "$mid" ]] || continue
      python3 "$HELPER" react --chat-id "$cid" --message-id "$mid" --emoji "👀" >/dev/null 2>&1 || true
    done < <(printf '%s' "$new_messages" | jq -r '.[] | select(.media_kind != "service") | "\(.chat_id)\t\(.message_id)"')
  fi
fi

new_offset="$(printf '%s' "$raw" | jq -r '([.result[].update_id] | max) + 1')"
new_state="$(printf '%s' "$state" | jq -c --argjson off "$new_offset" '.offset = $off')"
hook_state_set "$new_state"
fi

# --- atomically reclaim stale inflight batches (>600s) and inspect queued batches ---
to_wake="$(
  (
    flock -w 10 9
    cut="$((now_s - RECLAIM_SECS))"
    tmp="$PENDING.tmp.$$"
    if jq --argjson cut "$cut" \
      '[.[] | if .status == "inflight" and .woken_at != null and .woken_at < $cut then .status = "queued" | .woken_at = null else . end]' \
      "$PENDING" > "$tmp" 2>/dev/null; then
      mv "$tmp" "$PENDING"; chmod 600 "$PENDING" 2>/dev/null || true
    else
      rm -f "$tmp"
    fi
    jq -c '[.[] | select(.status == "queued")]' "$PENDING"
  ) 9>"$LOCK_FILE"
)"

if [[ "$(printf '%s' "$to_wake" | jq -r 'length')" == "0" ]]; then
  silent "no new telegram messages"
fi

# --- warm worker owns queued batches while its heartbeat is fresh ---
WARM="$QUEUE_DIR/warm.json"
if [[ -s "$WARM" ]]; then
  warm_hb="$(jq -r '.last_heartbeat // 0' "$WARM" 2>/dev/null || printf '0')"
  if [[ "$warm_hb" =~ ^[0-9]+$ ]] && (( now_s - warm_hb < 60 )); then
    log "warm_worker_active" "$(jq -cn --argjson n "$(printf '%s' "$to_wake" | jq -r 'length')" '{queued_batches: $n}')"
    silent "warm worker active"
  fi
fi

wake_messages="$(printf '%s' "$to_wake" | jq -c '[.[].messages[]]')"
wake_callbacks="$(printf '%s' "$to_wake" | jq -c '[.[].callbacks[]]')"
wake_batch_ids="$(printf '%s' "$to_wake" | jq -c '[.[].batch_id]')"
allowlist="$(printf '%s' "$state" | jq -c '.allowlist // []')"
payload="$(jq -cn --argjson batches "$to_wake" --argjson messages "$wake_messages" \
  --argjson callbacks "$wake_callbacks" --argjson allowlist "$allowlist" \
  --argjson batch_ids "$wake_batch_ids" \
  '{batches: $batches, messages: $messages, callbacks: $callbacks, allowlist: $allowlist, batch_ids: $batch_ids}')"
log "messages_received" "$(jq -cn --argjson n "$(printf '%s' "$wake_messages" | jq -r 'length')" \
  --argjson c "$(printf '%s' "$wake_callbacks" | jq -r 'length')" '{count: $n, callbacks: $c}')"

# Mark inflight BEFORE wake under lock; revert on wake failure.
jq_write_locked "$PENDING" --argjson ids "$wake_batch_ids" --argjson now "$now_s" \
  '[.[] | if (.batch_id as $b | ($ids | index($b)) != null) then .status = "inflight" | .woken_at = $now else . end]'
if wake "telegram messages received" "$payload"; then
  : # unreachable on success: wake() exits 0 inside _hatch_hook_emit
else
  log "wake_failed" "$(jq -cn --argjson ids "$wake_batch_ids" '{batch_ids: $ids}')"
  jq_write_locked "$PENDING" --argjson ids "$wake_batch_ids" \
    '[.[] | if (.batch_id as $b | ($ids | index($b)) != null) then .status = "queued" | .woken_at = null else . end]'
fi
