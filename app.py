from flask import (
	Flask,
	render_template,
	json,
	jsonify,
	request,
	session,
	redirect,
	url_for,
	send_file,
	abort,
	Response,
	send_from_directory
)
from dotenv import load_dotenv
load_dotenv()
from datetime import datetime, timedelta, timezone
from pathlib import Path
from loguru import logger
from bson import ObjectId, json_util
from bson.errors import InvalidId
import os
import sys
import logging
from threading import Lock, Thread
import config
from modules import classify, data_parser, news
# from modules.db import safe_connect_to_mongo # Uncomment if you want to use MongoDB for storing results


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "Data"
PARSED_OUTPUT_DIR = BASE_DIR / "parsed_output"
RESPONSE_JSON_PATH = BASE_DIR / "response.json"

PIPELINE_LOCK = Lock()
PIPELINE_STATE = {
	"running": False,
	"phase": "idle",
	"message": "Idle",
	"error": None,
	"started_at": None,
	"finished_at": None,
}

app = Flask(__name__)
app.config.update(config.default)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)

# Uncomment if you want to use MongoDB for storing results
# try:
# 	mongo_client, mongo_db = safe_connect_to_mongo(app.config.get("DEFAULT_MONGO_URI"), app.config.get("DEFAULT_MONGO_DB_NAME"))
# except Exception as exc:
# 	mongo_client, mongo_db = None, None
# 	logger.warning(f"MongoDB unavailable; dashboard will run without the database: {exc}")

logger.remove()
logger.add(sys.stdout, level="INFO", format="{time:YYYY-MM-DD HH:mm:ss} {level} {message}")
app.logger.handlers.clear()
app.logger.addHandler(logging.StreamHandler(sys.stdout))
app.logger.setLevel(logging.INFO)

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)
if not any(isinstance(handler, logging.StreamHandler) for handler in root_logger.handlers):
	root_handler = logging.StreamHandler(sys.stdout)
	root_handler.setLevel(logging.INFO)
	root_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
	root_logger.addHandler(root_handler)

logging.getLogger("modules.classify").setLevel(logging.INFO)
logging.getLogger("modules.data_parser").setLevel(logging.INFO)

# Start a background news fetcher that updates a local JSON file every 10 minutes
def _news_worker_loop():
	api_key = app.config.get("NEWS_API_KEY")
	out_path = BASE_DIR / "news_headlines.json"
	try:
		news.fetch_and_save_headlines(api_key, out_path)
	except Exception:
		logger.exception("Initial news fetch failed")

	import time
	while True:
		try:
			news.fetch_and_save_headlines(api_key, out_path)
		except Exception:
			logger.exception("Scheduled news fetch failed")
		time.sleep(600)

Thread(target=_news_worker_loop, daemon=True).start()

# log requests with nice formatting
@app.after_request
def log_request(response):
	logger.info(
		f"{request.remote_addr} {request.method} {request.full_path} {response.status_code}"
	)
	return response

logging.getLogger("werkzeug").disabled = True


def update_pipeline_state(**updates):
	with PIPELINE_LOCK:
		PIPELINE_STATE.update(updates)
		return dict(PIPELINE_STATE)


def get_pipeline_state():
	with PIPELINE_LOCK:
		return dict(PIPELINE_STATE)


def run_pipeline_job():
	try:
		classify.configure_logging()
		started_at = datetime.now(timezone.utc).isoformat()
		update_pipeline_state(
			running=True,
			phase="parsing",
			message="Parsing data folders...",
			error=None,
			started_at=started_at,
			finished_at=None,
		)
		data_parser.parse_all(DATA_DIR, PARSED_OUTPUT_DIR)
		update_pipeline_state(phase="classifying", message="Classifying parsed folders...")

		api_key = config.default.get("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY")
		if not api_key:
			raise SystemExit("GEMINI_API_KEY is not set in config.py or the environment")

		prompt_template = config.default.get("DEFAULT_USER_PROMPT") or classify.DEFAULT_USER_PROMPT
		classify.run_classification(
			PARSED_OUTPUT_DIR,
			api_key=api_key,
			base_url=config.default.get("MODEL_BASE_URL") or classify.DEFAULT_BASE_URL,
			model=config.default.get("LLM_MODEL") or classify.DEFAULT_MODEL,
			prompt_template=prompt_template,
			output_path=RESPONSE_JSON_PATH,
			requests_per_minute=1000,
		)
		update_pipeline_state(running=False, phase="done", message="Parsing and classification finished", error=None, finished_at=datetime.now(timezone.utc).isoformat())
	except Exception as exc:
		logger.exception("Pipeline failed")
		update_pipeline_state(running=False, phase="error", message=f"Pipeline failed: {exc}", error=str(exc), finished_at=datetime.now(timezone.utc).isoformat())

#################################################################################
#####################				Endpoints				#####################
#################################################################################

@app.route("/")
def index():
	return send_from_directory(BASE_DIR, "main.html")


@app.route("/response.json")
def response_json():
	return send_from_directory(BASE_DIR, "response.json")


@app.route('/api/news/headlines')
def news_headlines():
	path = BASE_DIR / 'news_headlines.json'
	if not path.exists():
		return jsonify({"updated_at": None, "headlines": []})
	try:
		import json as _json
		content = _json.loads(path.read_text(encoding='utf-8'))
		return jsonify(content)
	except Exception:
		logger.exception('Failed to read news_headlines.json')
		return jsonify({"updated_at": None, "headlines": []}), 500


@app.get("/api/pipeline/status")
def pipeline_status():
	return jsonify(get_pipeline_state())


@app.post("/api/pipeline/run")
def pipeline_run():
	state = get_pipeline_state()
	if state.get("running"):
		return jsonify(state), 409

	update_pipeline_state(running=True, phase="queued", message="Starting parsing and classification...", error=None, started_at=None, finished_at=None)
	Thread(target=run_pipeline_job, daemon=True).start()
	return jsonify(get_pipeline_state()), 202


@app.route("/filestore/market_research/<folder>/<path:filename>")
def market_research_assets(folder: str, filename: str):
	folder_path = DATA_DIR / folder
	if not folder_path.exists() or not folder_path.is_dir():
		abort(404)
	return send_from_directory(folder_path, filename)


@app.route('/assets/<path:filename>')
def assets(filename: str):
	assets_dir = BASE_DIR / 'assets'
	if not assets_dir.exists() or not assets_dir.is_dir():
		abort(404)
	return send_from_directory(assets_dir, filename)

if __name__ == "__main__":
	print("Starting the app")
	app.run(
		host="0.0.0.0",
		port=5000,
		debug=app.config.get("FLASK_DEBUG", False),
		use_reloader=False,
	)