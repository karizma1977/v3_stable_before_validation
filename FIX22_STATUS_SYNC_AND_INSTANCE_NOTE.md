# FIX22 - Status Sync and Instance Name

- Web Terminal BOT RUNNING/STOPPED pill now uses real process truth from `/status` (`bot_pid_running`).
- `/status` now returns `bot_running` and `engine_running` based on detected engine PID.
- Instance name field can be changed in the top bar; pressing Enter or leaving the field saves it to `config_override.json`.
- Group close sends clean group values and refreshes Positions/Status after action.

Instance name is stored as `bot_instance_name` in `config_override.json`.
