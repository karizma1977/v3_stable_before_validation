# FIX15 CSP Safe UI

Fixes the Web Terminal JavaScript syntax/CSP failure that made all buttons unresponsive.

Changes:
- fixed broken START/STOP alert strings that stopped the entire script from loading
- verified `apex_web_terminal.html` JavaScript with `node --check`
- kept FIX14 process routes and token manager changes
- UI label updated to FIX15 CSP SAFE UI

After rebuild, open `http://127.0.0.1:5050/terminal` and hard refresh.
