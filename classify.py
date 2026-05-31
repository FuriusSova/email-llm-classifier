from __future__ import annotations
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
from urllib import error, request

from config import default as config_defaults


DEFAULT_MODEL = config_defaults.get("OLLAMA_MODEL") or "qwen3:4b"
DEFAULT_BASE_URL = config_defaults.get("OLLAMA_BASE_URL") or "http://localhost:11434"
DEFAULT_TIMEOUT_SECONDS = None
DEFAULT_SYSTEM_PROMPT = config_defaults.get("DEFAULT_SYSTEM_PROMPT")
DEFAULT_USER_PROMPT = config_defaults.get("DEFAULT_USER_PROMPT")


logger = logging.getLogger(__name__)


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


def call_llm_api(
	*,
	base_url: str,
	model: str,
	system_prompt: str,
	user_prompt: str,
	timeout_seconds: int | None,
) -> str:
	logger.info("Sending prompt to Ollama model %s at %s", model, base_url)
	payload = {
		"model": model,
		"messages": [
			{"role": "system", "content": system_prompt},
			{"role": "user", "content": user_prompt},
		],
		"stream": False,
		"options": {"temperature": 0},
	}

	endpoint = f"{base_url.rstrip('/')}/api/chat"
	req = request.Request(
		endpoint,
		data=json.dumps(payload).encode("utf-8"),
		headers={"Content-Type": "application/json"},
		method="POST",
	)

	try:
		with request.urlopen(req, timeout=timeout_seconds) as response:
			response_data = json.loads(response.read().decode("utf-8"))
	except TimeoutError as exc:
		timeout_label = "indefinitely" if timeout_seconds is None else f"after {timeout_seconds} seconds"
		raise SystemExit(
			f"Ollama request timed out {timeout_label}. "
			"Try a smaller model or a shorter input folder."
		) from exc
	except error.HTTPError as exc:
		raise SystemExit(f"Ollama request failed: {exc.code} {exc.reason}") from exc
	except error.URLError as exc:
		raise SystemExit(f"Ollama request failed: {exc.reason}") from exc

	message = response_data.get("message") or {}
	response_text = (message.get("content") or "").strip()
	if not response_text:
		raise SystemExit("Ollama API response did not include message content")

	logger.info("Received %d characters from Ollama", len(response_text))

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
		description="Call a local Ollama model with the parsed contents of one email folder."
	)
	parser.add_argument(
		"folder",
		type=Path,
		help="Path to one parsed email folder inside parsed_output/.",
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
		help="Local Ollama model name to send to the API.",
	)
	parser.add_argument(
		"--base-url",
		type=str,
		default=DEFAULT_BASE_URL,
		help="Base URL for the local Ollama API.",
	)
	parser.add_argument(
		"--timeout",
		type=int,
		default=DEFAULT_TIMEOUT_SECONDS,
		help="Timeout in seconds to wait for the Ollama response. Use 0 or omit the flag to wait indefinitely.",
	)
	parser.add_argument(
		"--output",
		type=Path,
		default=None,
		help="Optional file to save the model response.",
	)
	parser.add_argument(
		"--log-file",
		type=Path,
		default=None,
		help="Optional file to write progress logs to.",
	)
	parser.add_argument(
		"--verbose",
		action="store_true",
		help="Show debug-level progress logs on the console.",
	)
	return parser


def configure_logging(verbose: bool, log_file: Path | None) -> None:
	log_level = logging.DEBUG if verbose else logging.INFO
	logging.basicConfig(
		level=log_level,
		format="%(asctime)s %(levelname)s %(name)s: %(message)s",
	)

	if log_file is not None:
		file_handler = logging.FileHandler(log_file, encoding="utf-8")
		file_handler.setLevel(log_level)
		file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
		logging.getLogger().addHandler(file_handler)


def main() -> int:
	parser = build_parser()
	args = parser.parse_args()
	configure_logging(args.verbose, args.log_file)

	if not args.folder.exists() or not args.folder.is_dir():
		raise SystemExit(f"Folder does not exist: {args.folder}")

	logger.info("Starting classification for folder %s", args.folder)

	prompt_template = load_prompt(args.prompt, args.prompt_file)
	logger.debug("Loaded prompt template (%d characters)", len(prompt_template))
	prompt_context = {
		"folder_name": args.folder.name,
		"source_file": "emailbody.txt",
		"pdf_attachment": build_pdf_attachment_list(args.folder),
		"email_text": build_email_text(args.folder),
		"pdf_text": build_pdf_text(args.folder),
	}
	logger.debug(
		"Prompt context prepared: folder_name=%s, email_text=%d chars, pdf_text=%d chars",
		prompt_context["folder_name"],
		len(prompt_context["email_text"]),
		len(prompt_context["pdf_text"]),
	)
	full_user_prompt = render_prompt(prompt_template, prompt_context)
	logger.debug("Rendered user prompt (%d characters)", len(full_user_prompt))

	response_text = call_llm_api(
		base_url=args.base_url,
		model=args.model,
		system_prompt=DEFAULT_SYSTEM_PROMPT,
		user_prompt=full_user_prompt,
		timeout_seconds=None if args.timeout in (None, 0) else args.timeout,
	)
	logger.info("LLM processing completed successfully")

	if args.output is not None:
		args.output.write_text(response_text, encoding="utf-8")
		logger.info("Saved response to %s", args.output)

	print(response_text)
	return 0


if __name__ == "__main__":
	raise SystemExit(main())