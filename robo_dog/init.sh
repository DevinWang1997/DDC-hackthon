#!/bin/sh
# BEGIN dexhand_mcp autostart
nohup /bin/bash /userdata/vbot/ddc/start_dexhand_mcp.sh </dev/null >>/userdata/vbot/ddc/logs/startup.log 2>&1 &
# END dexhand_mcp autostart
