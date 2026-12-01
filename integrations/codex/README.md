# Codex with VeilKit

Use the example provider configuration with a VeilKit package installed in the
active Python environment. Set `OPENAI_API_KEY` in the Codex environment and
start a gateway for the API that issued the credential.

```sh
python3 -m veilkit.gateway --provider openai --upstream https://api.openai.com
```

[config.example.toml](config.example.toml) shows the Responses provider. The
gateway defaults to `none` so Codex sees tokens. Use `--mode full` if the local
client should receive originals. That mode can put originals in local transcripts
or tool inputs. The example uses HTTP streaming and disables hosted web search.

The API-key example uses the public OpenAI API. For an existing ChatGPT login,
the account-authenticated route requires a separate live round trip. Test with
`requires_openai_auth = true` in place of `env_key` and the upstream endpoint
for the installed CLI's authentication mode. [Codex config reference](https://learn.chatgpt.com/docs/config-file/config-reference)
