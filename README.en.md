# Multi-AI Roundtable

[简体中文](README.md) | English

Ask one question and let several AI models answer in parallel, review each other's answers, and work toward a conclusion. A judge model scores how far apart they are. When they disagree too much, the discussion pauses for you to step in.

- **Seven supported models**: ChatGPT, DeepSeek, Qwen, Claude, Kimi, Zhipu GLM and Gemini. Use whichever ones you have keys for.
- **Adaptive number of rounds**: goes straight to the final answer once models converge, and pauses for you when disagreement is high or stops falling.
- **Independent judge**: prefers a configured model that is not taking part, and tells you when that isn't possible.
- **Layered clarification**: uses the Six Thinking Hats to split a disagreement into facts, reasoning, definitions and values. Value trade-offs are left to you.
- **Full control**: cancel and roll back a step, exclude or restore a model, or end the discussion.
- **Web and command line** share one engine. The web interface is available in Simplified Chinese, English and Japanese.

```mermaid
flowchart LR
    Q[Question and attachments] --> A[Models answer in parallel]
    A --> D{Judge scores divergence}
    D -->|Converged or out of rounds| F[Final answer]
    D -->|Moderate| R[Cross-review]
    D -->|High or stalled| H[Human input]
    H --> R
    R --> D
```

## Requirements

| What | Version | Notes |
|---|---|---|
| Operating system | Windows, macOS or Linux | `start.bat` is for Windows only |
| [Python](https://www.python.org/downloads/) | 3.10 or later | The code uses syntax introduced in 3.10. On Windows, tick "Add Python to PATH" in the installer |
| pip | Included with Python | Installs the libraries below |
| Browser | A recent Chrome, Edge, Firefox or Safari | Not needed for the command line |
| API key | At least one, ideally two or more | See [API keys](#api-keys) |
| Network | Access to the APIs of the models you choose | Models run on the providers' servers, so no GPU is needed |
| [Git](https://git-scm.com/downloads) | Optional | For cloning; you can also download a ZIP from GitHub |

Node.js, a database and Docker are not required.

The Python libraries are listed in `requirements.txt` and are installed in [Quick start](#quick-start):

| Library | Minimum | Used for |
|---|---|---|
| `fastapi` | 0.110.0 | Web backend |
| `uvicorn[standard]` | 0.29.0 | Running the web server |
| `pydantic` | 2.6.0 | Validating requests |
| `openai` | 1.30.0 | ChatGPT, DeepSeek, Qwen, Kimi, Zhipu GLM and Gemini |
| `anthropic` | 0.30.0 | Claude |
| `python-dotenv` | 1.0.0 | Reading `.env` |
| `requests` | 2.31.0 | Fetching web links |
| `beautifulsoup4` | 4.12.0 | Extracting text from web pages |

Check your Python version:

```bash
python --version        # may be python3 on macOS / Linux
```

A virtual environment in the project folder is recommended, to avoid conflicts with other projects:

```bash
python -m venv .venv
.venv\Scripts\activate           # Windows CMD
source .venv/bin/activate        # macOS / Linux
```

## Quick start

Check the [requirements](#requirements), then run this in the project folder:

```bash
pip install -r requirements.txt
cp .env.example .env        # Windows CMD: copy .env.example .env
# Edit .env and add at least one API key (two or more to see cross-review)
uvicorn app:app
```

Open http://127.0.0.1:8000 and choose English from the 🌐 menu. On Windows, you can also double-click `start.bat` once `.env` is ready.

## API keys

| Model | Variable | Get a key |
|---|---|---|
| ChatGPT | `OPENAI_API_KEY` | https://platform.openai.com/api-keys |
| DeepSeek | `DEEPSEEK_API_KEY` | https://platform.deepseek.com/api_keys |
| Qwen | `DASHSCOPE_API_KEY` | https://dashscope.console.aliyun.com/apiKey |
| Claude | `ANTHROPIC_API_KEY` | https://console.anthropic.com/settings/keys |
| Kimi | `MOONSHOT_API_KEY` | https://platform.moonshot.cn/console/api-keys |
| Zhipu GLM | `ZHIPU_API_KEY` | https://open.bigmodel.cn/usercenter/apikeys |
| Gemini | `GOOGLE_API_KEY` | https://aistudio.google.com/apikey |

Models without a key are skipped. Model names can also be changed in `.env`; providers retire old names from time to time, so check their documentation if you get a "model not found" error.

## Security and privacy

- Never commit `.env`.
- Set `ACCESS_TOKEN` if anyone else can reach the server, and use HTTPS on the public internet. Without a token, anyone with the address can spend your API credit.
- Link fetching only connects to public addresses. There is no rate limiting or multi-user isolation, so running this as a public service is not recommended.
- Questions and attachments are sent to the providers of the models you use. Do not submit sensitive content.

## Command line

```bash
python main.py "Should a struggling company cut staff or cut pay?" --lang en
```

| Option | Purpose | Default |
|---|---|---|
| `--max-rounds` | Maximum cross-review rounds | 3 |
| `--human-threshold` | Pause for input at or above this divergence score | 6 |
| `--converge-threshold` | Treat as converged at or below this score | 3 |
| `--no-human` | Run without pausing | off |
| `--models` | Models to include, e.g. `ChatGPT,Claude` | all configured |
| `--judge` | Model to use as judge | automatic |
| `--lang` | Language of the models' answers: `zh`, `en` or `ja` | `zh` |
| `--attach` | Attach one image or text file | none |
| `--url` | Add the text of a web page | none |
| `--save` | Save the discussion as Markdown | none |

At a pause, you can type an opinion or use `/clarify`, `/exclude`, `/restore`, `/final` or `/stop`. Press Ctrl+C to cancel and roll back a running step. Command-line prompts are currently in Chinese only.

## How scoring works

After each round, the judge compares only the models' final positions and returns a score from 0 (same conclusion) to 10 (directly opposed).

- **At or below the convergence threshold**: go to the final answer.
- **At or above the human threshold**: pause for your input.
- **In between**: run another round, unless the score has not dropped since the last one, in which case it pauses.

Your input is passed to every model as new information or a constraint. Models are told to change their view only if it affects their reasoning.

## Limitations

- Sessions are held in memory and are lost when the server restarts.
- Scores depend on the judge model and can be wrong.
- There is no token or cost tracking, and failed calls are not retried by the discussion engine.
- PDF and Word attachments are not supported. Images need a model with vision support.
- Pages that need a login or JavaScript cannot be fetched.

The [Chinese README](README.md) covers the design in more detail.

## Disclaimer

This is an independent personal project, not affiliated with or endorsed by any of the model providers above. Names and trademarks belong to their respective owners.
