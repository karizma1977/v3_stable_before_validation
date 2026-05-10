# FIX24 Stream Health Badge

Fixes the Web Terminal stream badge so it is not permanently stuck on `STREAM RETRYING`.

Behavior:
- Fresh `/status` response or SSE status event => `STREAM OK` green.
- No fresh status for >15 seconds => `STREAM RETRYING` amber.
- No fresh status for >30 seconds/server failure => `STREAM OFFLINE` red.

This avoids stale EventSource reconnect events leaving the UI yellow while the bot is clearly receiving fresh scan/status data.
