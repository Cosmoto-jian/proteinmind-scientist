#!/bin/bash
read -r prompt
printf '%s\n' '{"type":"agent_start"}'
printf '%s\n' '{"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"hi"}}'
printf '%s\n' '{"type":"tool_execution_start","toolCallId":"1","toolName":"bash","args":{"command":"ppb-api GET /api/health"}}'
printf '%s\n' '{"type":"tool_execution_end","toolCallId":"1","toolName":"bash","result":{"content":[]},"isError":false,"durationMs":5}'
printf '%s\n' '{"type":"message_end","message":{"role":"assistant","usage":{"input":3,"output":2,"cost":{"input":0.005,"output":0.005,"total":0.01}}}}'
printf '%s\n' '{"type":"agent_settled","aborted":false}'