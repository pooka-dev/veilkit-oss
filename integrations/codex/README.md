# Codex with VeilKit

Use the example provider configuration with a VeilKit package installed in the
active Python environment. Set `OPENAI_API_KEY` in the Codex environment and
start a gateway for the API that issued the credential.

```sh
python3 -m veilkit.gateway --provider openai --upstream https://api.openai.com
```

The gateway applies VeilKit's universal rules. Add `--regions KR` or a
comma-separated list such as `--regions KR,US` for national identifiers and
local phone formats. `--packs`, `--glossary`, `--allow`, `--token-mode` and
`--repeat-kinds` work as described in the [Claude Code guide](../claude-code/README.md#behavior).

[config.example.toml](config.example.toml) shows the Responses provider. The
gateway defaults to `tools`: the model's text keeps tokens, and function call
arguments are restored so local commands run with the original values. Before
0.4 the default was `none`; pass `--mode none` to keep tokens in tool calls as
well. Custom tool input, such as a patch, has its tokens restored. Use
`--mode full` if Codex should also receive original text. That mode can put
originals in local transcripts. The example uses HTTP streaming and disables
hosted web search.

`--numeric-args preserve_type` sends synthetic numbers of the same shape for
sensitive numbers in tool data, and `--numeric-keys amount,*_id` replaces the
numbers under matching keys. The gateway restores them only as JSON numbers in
function call arguments, never in text or custom tool input. A synthetic
number that the model writes into a shell command string or a patch stays
synthetic, so the command or patch runs with it. Arithmetic on synthetic
numbers is not restored. This option cannot be combined with `--mode none`,
because local tools would run with synthetic values.

The API-key example uses the public OpenAI API. For an existing ChatGPT login,
the account-authenticated route requires a separate live round trip. Test with
`requires_openai_auth = true` in place of `env_key` and the upstream endpoint
for the installed CLI's authentication mode. [Codex config reference](https://learn.chatgpt.com/docs/config-file/config-reference)
