#!/bin/bash
read -r prompt
printf '%s\n' '{"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"x"}}'
exit 3