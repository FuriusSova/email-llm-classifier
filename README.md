# Market research email classifier

A Flask dashboard for classifying investment research emails with Gemini. Each email lives in its own folder. The parser extracts text from HTML and PDFs, then the classifier uses the prompts in [config.py](config.py) to produce structured results for the dashboard.

## Try a synthetic email

Use Python 3.10 or later. From the project root on macOS or Linux, create a virtual environment and one example message.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install Flask python-dotenv loguru pymongo beautifulsoup4 PyMuPDF requests
mkdir -p Data/example
printf '%s\n' '<p>Research update on the European energy sector.</p>' > Data/example/emailbody.html
```

Set `GEMINI_API_KEY` in a private local `.env` file. `NEWS_API_KEY` supplies the separate headlines feature. Run `python app.py` and open [the dashboard](http://127.0.0.1:5000). The server binds to all interfaces, so use an isolated development environment.

## Run and inspect the pipeline

```sh
curl -X POST http://127.0.0.1:5000/api/pipeline/run
curl http://127.0.0.1:5000/api/pipeline/status
```

The first request queues a background job. Check the status until the phase is `done` or `error`. Inspect `parsed_output/` to diagnose extraction problems and `response.json` for classification results. Back up existing results before rerunning.

[The parser](modules/data_parser.py) accepts `emailbody.html` and accompanying PDFs and images in each subfolder of `Data/`. [The classifier](modules/classify.py) can send message contents and attachments to the configured model provider. Use only material approved for that service. Keep source emails, output files and keys private.
