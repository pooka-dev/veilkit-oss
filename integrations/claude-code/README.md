# Claude Code with VeilKit

Use a local terminal with Python 3.11+ and an installed VeilKit package. Run the
gateway and Claude Code in the same shell so the display hook inherits the same
local secret.

```sh
export VEILKIT_DISPLAY_TOKEN="$(python3 -c 'from secrets import token_urlsafe; print(token_urlsafe(32))')"
python3 -m veilkit.gateway --provider anthropic --upstream https://api.anthropic.com &
veilkit_gateway_pid=$!
ANTHROPIC_BASE_URL=http://127.0.0.1:8765 claude --plugin-dir "$PWD/integrations/claude-code"
kill "$veilkit_gateway_pid"
unset VEILKIT_DISPLAY_TOKEN
```

Launch from the repository root. If the gateway uses another port, set
`VEILKIT_GATEWAY_PORT` to the same port in the hook environment and update
`ANTHROPIC_BASE_URL`. Keep the upstream matched to the credentials used by
the CLI.

The default `display` mode keeps tokens in the model's text and restores tool
inputs locally. The MessageDisplay hook restores terminal text in Claude Code's
whole-line batches. A failed or unavailable hook leaves the token visible.
The gateway also handles arbitrary upstream SSE boundaries in `full` mode and
for tool inputs in `display` mode.

The gateway has been tested with a synthetic Anthropic upstream. Check a two-turn
round trip on your Claude Code version before using an existing subscription
session. [Gateway setup](https://code.claude.com/docs/en/llm-gateway) ·
[MessageDisplay hook](https://code.claude.com/docs/en/hooks#messagedisplay)
