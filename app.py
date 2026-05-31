from flask import (
	Flask,
	render_template,
	json,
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
from datetime import timedelta
from pathlib import Path
from loguru import logger
from bson import ObjectId, json_util
from bson.errors import InvalidId
import os
import sys
import logging
import config
from modules.db import safe_connect_to_mongo


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "Data"

app = Flask(__name__)
app.config.update(config.default)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)

try:
	mongo_client, mongo_db = safe_connect_to_mongo(app.config.get("DEFAULT_MONGO_URI"), app.config.get("DEFAULT_MONGO_DB_NAME"))
except Exception as exc:
	mongo_client, mongo_db = None, None
	logger.warning(f"MongoDB unavailable; dashboard will run without the database: {exc}")

logger.remove()
logger.add(sys.stdout, level="INFO", format="{time:YYYY-MM-DD HH:mm:ss} {level} {message}")
app.logger.handlers.clear()
app.logger.addHandler(logging.StreamHandler(sys.stdout))
app.logger.setLevel(logging.INFO)

# log requests with nice formatting
@app.after_request
def log_request(response):
	logger.info(
		f"{request.remote_addr} {request.method} {request.full_path} {response.status_code}"
	)
	return response

logging.getLogger("werkzeug").disabled = True

#################################################################################
#####################				Endpoints				#####################
#################################################################################

@app.route("/")
def index():
	return send_from_directory(BASE_DIR, "main.html")


@app.route("/response.json")
def response_json():
	return send_from_directory(BASE_DIR, "response.json")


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
	app.run(host="0.0.0.0", port=5000, debug=app.config.get("FLASK_DEBUG", False), use_reloader=app.config.get("FLASK_DEBUG", False))