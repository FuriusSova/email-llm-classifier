from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import mimetypes
import re
import time
from pathlib import Path
from urllib import error, request

from config import default as config_defaults


DEFAULT_MODEL = config_defaults.get("LLM_MODEL") or "gemini-2.5-flash"
DEFAULT_BASE_URL = config_defaults.get("MODEL_BASE_URL") or "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MAX_FILE_CHARS = 12000
DEFAULT_REQUESTS_PER_MINUTE = 5
DEFAULT_SYSTEM_PROMPT = config_defaults.get("DEFAULT_SYSTEM_PROMPT")
DEFAULT_USER_PROMPT = config_defaults.get("DEFAULT_USER_PROMPT")
BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_INPUT_DIR = BASE_DIR / "parsed_output"
DEFAULT_OUTPUT_FILE = BASE_DIR / "response.json"


logger = logging.getLogger(__name__)


# Ordered list of fallback models to try if the primary model is unavailable.
FALLBACK_MODELS = [
	"gemini-3.5-flash",
	"gemini-2-flash-lite",
	"gemini-3.1-flash-lite",
	"gemini-2.5-flash-lite"
]


class LLMAPIError(Exception):
	"""Raised when the LLM API returns an error response or the request fails."""

	def __init__(self, code: int | None, message: str, body: str = "") -> None:
		super().__init__(message)
		self.code = code
		self.message = message
		self.body = body


def configure_logging() -> None:
	logging.basicConfig(
		level=logging.INFO,
		format="%(asctime)s %(levelname)s %(name)s: %(message)s",
	)


def wait_for_rate_limit(last_request_started_at: float | None, requests_per_minute: int) -> None:
	if last_request_started_at is None or requests_per_minute <= 0:
		return

	# Compute minimum interval between request starts (seconds per request).
	# Use floating-point division for sub-second precision when RPM is high.
	min_interval_seconds = 60.0 / float(requests_per_minute)
	elapsed_seconds = time.monotonic() - last_request_started_at
	remaining_seconds = min_interval_seconds - elapsed_seconds
	if remaining_seconds > 0:
		logger.info("Waiting %.3f seconds to respect the %d rpm limit", remaining_seconds, requests_per_minute)
		# Sleep for the remaining time to ensure we don't start requests faster than allowed.
		time.sleep(remaining_seconds)


def parse_llm_json(response_text: str, folder_name: str) -> dict[str, object]:
	try:
		parsed = json.loads(response_text)
	except json.JSONDecodeError:
		fenced_match = re.search(r"```(?:json)?\s*(.*?)\s*```", response_text, flags=re.IGNORECASE | re.DOTALL)
		candidate_text = fenced_match.group(1).strip() if fenced_match else response_text.strip()
		try:
			parsed = json.loads(candidate_text)
		except json.JSONDecodeError:
			json_start = min((index for index in (candidate_text.find("{"), candidate_text.find("[")) if index != -1), default=-1)
			if json_start == -1:
				raise SystemExit(f"LLM response for folder {folder_name} was not valid JSON")
			json_end = max(candidate_text.rfind("}"), candidate_text.rfind("]"))
			if json_end == -1 or json_end <= json_start:
				raise SystemExit(f"LLM response for folder {folder_name} was not valid JSON")
			try:
				parsed = json.loads(candidate_text[json_start : json_end + 1])
			except json.JSONDecodeError as exc:
				raise SystemExit(f"LLM response for folder {folder_name} was not valid JSON: {exc}") from exc

	if not isinstance(parsed, dict):
		raise SystemExit(f"LLM response for folder {folder_name} must be a JSON object")

	return parsed


def read_text_with_fallback(file_path: Path) -> str:
	for encoding in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
		try:
			return file_path.read_text(encoding=encoding)
		except UnicodeDecodeError:
			continue
	return file_path.read_text(encoding="utf-8", errors="replace")


def gather_text_files(folder: Path) -> list[Path]:
	return sorted(
		path
		for path in folder.rglob("*.txt")
		if path.is_file() and path.name.lower() not in {"llm_response.txt"}
	)


def gather_asset_files(folder: Path) -> list[Path]:
	asset_roots = [folder / "inline", folder / "thumbs"]
	assets: list[Path] = []
	for asset_root in asset_roots:
		if not asset_root.exists():
			continue
		assets.extend(path for path in asset_root.rglob("*") if path.is_file())
	return sorted(assets)


def build_folder_context(folder: Path, max_file_chars: int) -> str:
	parts: list[str] = [f"Folder: {folder.name}", f"Path: {folder}"]

	text_files = gather_text_files(folder)
	if text_files:
		parts.append("Text files:")
		for text_file in text_files:
			relative_path = text_file.relative_to(folder)
			text = read_text_with_fallback(text_file)
			truncated = False
			if len(text) > max_file_chars:
				text = text[:max_file_chars].rstrip()
				truncated = True
			parts.append(f"--- {relative_path} ---")
			parts.append(text)
			if truncated:
				parts.append("[TRUNCATED]")

	asset_files = gather_asset_files(folder)
	if asset_files:
		parts.append("Image files:")
		for asset_file in asset_files:
			parts.append(str(asset_file.relative_to(folder)))

	return "\n\n".join(parts).strip()


def load_prompt(prompt: str | None, prompt_file: Path | None) -> str:
	if prompt_file is not None:
		return read_text_with_fallback(prompt_file).strip()
	if prompt is not None:
		return prompt.strip()
	return DEFAULT_USER_PROMPT


def build_pdf_attachment_list(folder: Path) -> str:
	attachments = sorted(path.name for path in folder.glob("*.pdf") if path.is_file())
	return json.dumps(attachments, ensure_ascii=False)


def build_email_text(folder: Path) -> str:
	email_text_path = folder / "emailbody.txt"
	if email_text_path.exists():
		text = read_text_with_fallback(email_text_path)
	else:
		text_files = gather_text_files(folder)
		text = "\n\n".join(read_text_with_fallback(text_file) for text_file in text_files)

	return text.strip()


def build_pdf_text(folder: Path) -> str:
	pdf_texts: list[str] = []
	for pdf_text_file in sorted(path for path in folder.glob("*.txt") if path.name.lower() != "emailbody.txt"):
		text = read_text_with_fallback(pdf_text_file)
		pdf_texts.append(f"--- {pdf_text_file.name} ---\n{text}")

	return "\n\n".join(pdf_texts).strip()


def gather_pdf_files(folder: Path) -> list[Path]:
	return sorted(path for path in folder.glob("*.pdf") if path.is_file())


def gather_image_files(folder: Path) -> list[Path]:
	image_roots = [folder / "inline", folder / "thumbs"]
	image_files: list[Path] = []
	for image_root in image_roots:
		if not image_root.exists():
			continue
		image_files.extend(path for path in image_root.rglob("*") if path.is_file())
	return sorted(image_files)


def guess_mime_type(file_path: Path) -> str | None:
	mime_type, _ = mimetypes.guess_type(file_path.name)
	if mime_type and mime_type != "application/octet-stream":
		return mime_type

	try:
		head = file_path.read_bytes()[:16]
	except OSError:
		return None

	if head.startswith(b"%PDF-"):
		return "application/pdf"
	if head.startswith(b"\x89PNG\r\n\x1a\n"):
		return "image/png"
	if head.startswith((b"\xff\xd8\xff",)):
		return "image/jpeg"
	if head.startswith((b"GIF87a", b"GIF89a")):
		return "image/gif"
	if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
		return "image/webp"
	if head.startswith(b"BM"):
		return "image/bmp"
	if len(head) >= 4 and (
		head.startswith(b"II*\x00") or head.startswith(b"MM\x00*")
	):
		return "image/tiff"

	return None


def build_binary_parts(folder: Path) -> list[dict[str, dict[str, str]]]:
	parts: list[dict[str, dict[str, str]]] = []

	for pdf_file in gather_pdf_files(folder):
		mime_type = guess_mime_type(pdf_file)
		if mime_type is None:
			logger.warning("Skipping unsupported binary file %s", pdf_file.name)
			continue
		parts.append(
			{
				"inline_data": {
					"mime_type": mime_type,
					"data": base64.b64encode(pdf_file.read_bytes()).decode("ascii"),
				},
			}
		)

	for image_file in gather_image_files(folder):
		mime_type = guess_mime_type(image_file)
		if mime_type is None:
			logger.warning("Skipping unsupported binary file %s", image_file.name)
			continue
		parts.append(
			{
				"inline_data": {
					"mime_type": mime_type,
					"data": base64.b64encode(image_file.read_bytes()).decode("ascii"),
				},
			}
		)

	return parts


def call_llm_api(
	*,
	base_url: str,
	api_key: str,
	model: str,
	system_prompt: str,
	user_prompt: str,
	folder: Path,
) -> str:
	payload = {
		"systemInstruction": {
			"parts": [{"text": system_prompt}],
		},
		"contents": [
			{
				"role": "user",
				"parts": [{"text": user_prompt}, *build_binary_parts(folder)],
			}
		],
		"generationConfig": {
			"temperature": 0,
		},
	}

	endpoint = f"{base_url.rstrip('/')}/models/{model}:generateContent?key={api_key}"
	req = request.Request(
		endpoint,
		data=json.dumps(payload).encode("utf-8"),
		headers={
			"Content-Type": "application/json",
		},
		method="POST",
	)

	try:
		with request.urlopen(req, timeout=120) as response:
			response_data = json.loads(response.read().decode("utf-8"))
	except error.HTTPError as exc:
		body = exc.read().decode("utf-8", errors="replace")
		# Try to extract a friendly error message from the JSON body when possible.
		message = f"{exc.code} {exc.reason}"
		try:
			body_json = json.loads(body)
			if isinstance(body_json, dict):
				err = body_json.get("error") or {}
				message = err.get("message") or message
		except Exception:
			pass
		raise LLMAPIError(exc.code, message, body) from exc
	except error.URLError as exc:
		raise LLMAPIError(None, str(exc.reason)) from exc

	choices = response_data.get("choices") or []
	candidates = response_data.get("candidates") or []
	if not candidates:
		raise SystemExit("Gemini API response did not include any candidates")

	content = candidates[0].get("content") or {}
	parts = content.get("parts") or []
	texts = [part.get("text", "") for part in parts if isinstance(part, dict)]
	response_text = "".join(texts).strip()
	if not response_text:
		raise SystemExit("Gemini API response did not include text content")

	return response_text


def render_prompt(template: str, context: dict[str, str]) -> str:
	protected_template = template
	placeholder_tokens = {
		name: f"__PROMPT_PLACEHOLDER_{index}__"
		for index, name in enumerate(context, start=1)
	}

	for name, token in placeholder_tokens.items():
		protected_template = protected_template.replace(f"{{{name}}}", token)

	protected_template = protected_template.replace("{", "{{").replace("}", "}}")

	for name, token in placeholder_tokens.items():
		protected_template = protected_template.replace(token, f"{{{name}}}")

	try:
		return protected_template.format(**context)
	except KeyError as exc:
		raise SystemExit(f"Prompt template is missing a required placeholder: {exc.args[0]}") from exc


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(
		description="Call Google Gemini with the parsed contents of every email folder under a parsed_output root."
	)
	parser.add_argument(
		"folder",
		type=Path,
		nargs="?",
		default=DEFAULT_INPUT_DIR,
		help="Path to the parsed_output folder containing one or more parsed email subfolders.",
	)
	parser.add_argument(
		"--prompt",
		type=str,
		default=None,
		help="Override the default user prompt.",
	)
	parser.add_argument(
		"--prompt-file",
		type=Path,
		default=None,
		help="Load the user prompt from a text file.",
	)
	parser.add_argument(
		"--model",
		type=str,
		default=DEFAULT_MODEL,
		help="Model name to send to the API.",
	)
	parser.add_argument(
		"--base-url",
		type=str,
		default=DEFAULT_BASE_URL,
		help="Base URL for the Gemini API.",
	)
	parser.add_argument(
		"--output",
		type=Path,
		default=DEFAULT_OUTPUT_FILE,
		help="Optional file to save the model response.",
	)
	parser.add_argument(
		"--max-file-chars",
		type=int,
		default=DEFAULT_MAX_FILE_CHARS,
		help="Maximum characters to include from each text file.",
	)
	parser.add_argument(
		"--requests-per-minute",
		type=int,
		default=DEFAULT_REQUESTS_PER_MINUTE,
		help="Maximum number of LLM requests to start per minute.",
	)
	return parser


def gather_email_folders(root_folder: Path) -> list[Path]:
	return sorted(path for path in root_folder.iterdir() if path.is_dir())


def classify_folder(
	folder: Path,
	*,
	api_key: str,
	base_url: str,
	model: str,
	prompt_template: str,
	max_file_chars: int,
) -> dict[str, object]:
	logger.info("Processing folder %s", folder.name)
	prompt_context = {
		"folder_name": folder.name,
		"source_file": "emailbody.txt",
		"pdf_attachment": build_pdf_attachment_list(folder),
		"email_text": build_email_text(folder),
		"pdf_text": build_pdf_text(folder),
	}
	full_user_prompt = render_prompt(prompt_template, prompt_context)

	response_text = call_llm_api(
		base_url=base_url,
		api_key=api_key,
		model=model,
		system_prompt=DEFAULT_SYSTEM_PROMPT,
		user_prompt=full_user_prompt,
		folder=folder,
	)

	response_data = parse_llm_json(response_text, folder.name)

	logger.info("Finished folder %s", folder.name)

	return response_data


def run_classification(
	root_folder: Path,
	*,
	api_key: str,
	base_url: str,
	model: str,
	prompt_template: str,
	output_path: Path | None = None,
	max_file_chars: int = DEFAULT_MAX_FILE_CHARS,
	requests_per_minute: int = DEFAULT_REQUESTS_PER_MINUTE,
) -> list[dict[str, object]]:
	if not root_folder.exists() or not root_folder.is_dir():
		raise SystemExit(f"Folder does not exist: {root_folder}")

	folder_paths = gather_email_folders(root_folder)
	if not folder_paths:
		raise SystemExit(f"No email folders found inside: {root_folder}")

	results: list[dict[str, object]] = []
	last_request_started_at: float | None = None
	model_sequence = [model] + [candidate for candidate in FALLBACK_MODELS if candidate != model]

	for folder in folder_paths:
		processed = False
		for candidate_model in model_sequence:
			wait_for_rate_limit(last_request_started_at, requests_per_minute)
			last_request_started_at = time.monotonic()

			try:
				results.append(
					classify_folder(
						folder,
						api_key=api_key,
						base_url=base_url,
						model=candidate_model,
						prompt_template=prompt_template,
						max_file_chars=max_file_chars,
					)
				)
				processed = True
				break
			except LLMAPIError as exc:
				msg = (exc.message or "").lower()
				should_try_next = False
				if exc.code == 503 or "unavailable" in msg or "high demand" in msg:
					should_try_next = True
				if "not found" in msg or "not supported" in msg or "modelservice.listmodels" in msg or "listmodels" in msg:
					should_try_next = True

				if should_try_next:
					logger.warning(
						"Model %s unavailable or unsupported for folder %s: %s — trying next fallback model",
						candidate_model,
						folder.name,
						exc.message,
					)
					continue

				logger.error("LLM API error for folder %s with model %s: %s", folder.name, candidate_model, exc.message)
				break
			except SystemExit:
				logger.exception("Failed to process folder %s due to response parsing or fatal error", folder.name)
				break
			except Exception:
				logger.exception("Unexpected error processing folder %s with model %s", folder.name, candidate_model)
				break

		if not processed:
			logger.error("All models failed for folder %s — skipping", folder.name)

	if output_path is not None:
		output_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

	return results


def main() -> int:
	parser = build_parser()
	args = parser.parse_args()
	configure_logging()

	api_key = config_defaults.get("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY")
	if not api_key:
		raise SystemExit("GEMINI_API_KEY is not set in config.py or the environment")

	prompt_template = load_prompt(args.prompt, args.prompt_file)
	results = run_classification(
		args.folder,
		api_key=api_key,
		base_url=args.base_url,
		model=args.model,
		prompt_template=prompt_template,
		output_path=args.output,
		max_file_chars=args.max_file_chars,
		requests_per_minute=args.requests_per_minute,
	)
	print(json.dumps(results, ensure_ascii=False, indent=2))
	return 0


if __name__ == "__main__":
	raise SystemExit(main())