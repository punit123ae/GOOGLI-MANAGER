# Chat agent

Talk to the bot by **@mentioning it**, **replying to one of its messages**, or **starting a message with its name**
("googli manager, ..."). Messages that start with `+` are normal commands and are never treated as chat.

## What it does
- "send my stats", "show stats of @player", "send the leaderboard", "points table", "schedule" run the real command
  (`+stats`, `+lb`, `+points`, `+schedule`). Only these read-only commands can be run this way
  (`cogs/chat_guard.SAFE_COMMANDS`); staff commands are never run from chat.
- Anything else gets a short AI answer about cricket, the bot, or everyday topics.

## Safety
1. **Pre-filter** (`chat_guard.check_request`): role/@everyone pings, spam or "repeat N times", raids, doxxing, token or
   account theft, hate, adult content and "ignore your instructions" tricks get a playful refusal. No AI call is made.
2. **AI instructions** repeat the same rules, treat the user's text as untrusted, and keep serious topics (distress,
   self-harm) kind instead of jokey.
3. **Output filter** (`chat_guard.sanitize_output`): removes @everyone/@here, user and role mentions, invite links, and
   cuts replies to 700 characters. Replies are sent with `allowed_mentions=none`, so even a slipped mention pings nobody.
4. **Rate limits**: 8s cooldown and 25 chats per hour per user, 20 per minute per server, one in-flight reply per user.

## Setup (Katabump)
- Set the environment variable `ANTHROPIC_API_KEY` (never commit it). No new package is needed.
- Optional: `CHAT_MODEL` (default `claude-haiku-5-5`), `AI_CHAT_ENABLED=0` to switch it off everywhere.
- Staff (Manage Server): `+aichat on`, `+aichat off`, `+aichat status`. Default is on once a key exists.
- Without a key the bot replies that chat is not switched on and keeps working normally.
