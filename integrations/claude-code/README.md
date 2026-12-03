# Claude Code with VeilKit

Use a local terminal with Python 3.11+ and an installed VeilKit package. Run the
gateway and Claude Code in the same shell so the display hook inherits the same
local secret. Launch from the repository root.

## macOS and Linux

```sh
export VEILKIT_DISPLAY_TOKEN="$(python3 -c 'from secrets import token_urlsafe; print(token_urlsafe(32))')"
python3 -m veilkit.gateway --provider anthropic --upstream https://api.anthropic.com &
veilkit_gateway_pid=$!
ANTHROPIC_BASE_URL=http://127.0.0.1:8765 claude --plugin-dir "$PWD/integrations/claude-code"
kill "$veilkit_gateway_pid"
unset VEILKIT_DISPLAY_TOKEN
```

## Windows

Install [Git for Windows](https://git-scm.com/downloads/win). Claude Code runs
hook commands with Git Bash when it is installed. Without Git Bash, the display
hook does not run and tokens stay visible in the terminal.

Run these lines in PowerShell. They use the virtual environment from the
[installation steps](../../README.md#install), so activation is not needed.
`VEILKIT_PYTHON` names the interpreter for the hook. On Windows, `python3` is
often missing or opens the Microsoft Store.

```powershell
$python = (Resolve-Path .venv\Scripts\python.exe).Path
$env:VEILKIT_PYTHON = $python
$env:VEILKIT_DISPLAY_TOKEN = & $python -c "from secrets import token_urlsafe; print(token_urlsafe(32))"
$gateway = Start-Process $python -ArgumentList "-m", "veilkit.gateway", "--provider", "anthropic", "--upstream", "https://api.anthropic.com" -NoNewWindow -PassThru
$env:ANTHROPIC_BASE_URL = "http://127.0.0.1:8765"
claude --plugin-dir "$PWD\integrations\claude-code"
Stop-Process -Id $gateway.Id
Remove-Item Env:ANTHROPIC_BASE_URL, Env:VEILKIT_DISPLAY_TOKEN, Env:VEILKIT_PYTHON
```

## Behavior

If the gateway uses another port, set `VEILKIT_GATEWAY_PORT` to the same port
in the hook environment and update `ANTHROPIC_BASE_URL`. Keep the upstream
matched to the credentials used by the CLI. The hook runs `python3` unless
`VEILKIT_PYTHON` is set.

The default `display` mode keeps tokens in the model's text and restores tool
inputs locally. The MessageDisplay hook restores terminal text in Claude Code's
whole-line batches. A failed or unavailable hook leaves the token visible.
The gateway also handles arbitrary upstream SSE boundaries in `full` mode and
for tool inputs in `display` mode.

During tool use, Claude Code adds `"caller": {"type": "direct"}` to tool calls.
It also sends `tool_addition` blocks with a tool definition and `tool_removal`
blocks with a tool name in system messages. The gateway accepts exactly these
shapes. It checks the definitions in `tool_addition` blocks the same way as the
request's `tools` list. Deferred tools such as WebSearch are loaded through
tool search, whose result names the tool in a `tool_reference` block. WebSearch
sends a separate request with Anthropic's `web_search` server tool. The gateway
forwards the search results and citations that the upstream returned earlier
in the same conversation, including their encrypted fields. It rejects a tool
name that VeilKit would mask. Other callers and unsupported blocks still fail
closed: the request returns 502 and the gateway forgets the conversation's
tokens. Start a new session after such a failure.

Read sends images and PDFs as attachments. By default the gateway replaces
each one with a notice such as `[VeilKit: image omitted]`, so Claude can say
that it did not see the file. Add `--attachments mask` to send a masked copy
instead. The gateway then runs Tesseract on each inline PNG, JPEG, WebP or PDF,
covers the values it would mask in text, and sends a new PNG or an image-only
PDF. It omits GIFs, URL or file references, and anything that fails to mask.
Install [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html)
with its language data and put the `tesseract` command on `PATH`. The Windows
installer uses `C:\Program Files\Tesseract-OCR`, which it does not add to
`PATH`. Select
languages with `--ocr-languages eng+kor`. Mask mode also needs VeilKit's
`image` and `pdf` extras, for example `'./packages/veilkit[image,pdf]'`. The
gateway checks Tesseract and the extras when it starts and exits if one is
missing. OCR can miss small, rotated or handwritten
text, so keep the default for files that must not leave the machine.
`--attachments reject` refuses requests with attachments, as earlier releases
did.

Tests cover the gateway with a synthetic Anthropic upstream. On Windows 11 x64,
Claude Code 2.1.335 completed a turn that used Write, Read, Edit, Grep, Glob
and Bash, and then a `--continue` turn. Requests reached the API without the
synthetic contact values, and the hook restored them in the display. A WebSearch
turn loaded the tool through tool search, ran one search and cited a source.
Read on a PNG and a PDF with a synthetic email and phone number returned the
omission notices by default. With `--attachments mask` and Tesseract 5.4.0,
Claude described black bars where the values had been, and OCR of the files
sent upstream found neither value. Check a two-turn round trip on your Claude
Code version before using an existing subscription session. [Gateway setup](https://code.claude.com/docs/en/llm-gateway) ·
[MessageDisplay hook](https://code.claude.com/docs/en/hooks#messagedisplay)
