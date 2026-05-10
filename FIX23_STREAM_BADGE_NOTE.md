# FIX23 — Stream Badge Reset

- Fixes Stream badge staying orange after successful SSE reconnect.
- Marks stream green (`STREAM OK`) whenever a fresh status event arrives.
- Keeps amber only when no fresh event was received for several seconds.
- Updates Web Terminal label to FIX23.

Build normally with `build_apex_v3_onedir.bat`.
