from __future__ import annotations

import argparse
import base64
import json
import os
import mimetypes
from pathlib import Path
from urllib import error, request

from config import default as config_defaults


DEFAULT_MODEL = config_defaults.get("LLM_MODEL") or "gemini-2.5-flash"
DEFAULT_BASE_URL = config_defaults.get("MODEL_BASE_URL") or "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MAX_FILE_CHARS = 12000
DEFAULT_SYSTEM_PROMPT = config_defaults.get("DEFAULT_SYSTEM_PROMPT")
DEFAULT_USER_PROMPT = config_defaults.get("DEFAULT_USER_PROMPT")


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


def guess_mime_type(file_path: Path) -> str:
	mime_type, _ = mimetypes.guess_type(file_path.name)
	if mime_type:
		return mime_type
	if file_path.suffix.lower() == ".pdf":
		return "application/pdf"
	return "application/octet-stream"


def build_binary_parts(folder: Path) -> list[dict[str, dict[str, str]]]:
	parts: list[dict[str, dict[str, str]]] = []

	for pdf_file in gather_pdf_files(folder):
		parts.append(
			{
				"inline_data": {
					"mime_type": guess_mime_type(pdf_file),
					"data": base64.b64encode(pdf_file.read_bytes()).decode("ascii"),
				},
			}
		)

	for image_file in gather_image_files(folder):
		parts.append(
			{
				"inline_data": {
					"mime_type": guess_mime_type(image_file),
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
		raise SystemExit(f"LLM API request failed: {exc.code} {exc.reason}") from exc
	except error.URLError as exc:
		raise SystemExit(f"LLM API request failed: {exc.reason}") from exc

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
		description="Call Google Gemini with the parsed contents of one email folder."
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
		default=None,
		help="Optional file to save the model response.",
	)
	parser.add_argument(
		"--max-file-chars",
		type=int,
		default=DEFAULT_MAX_FILE_CHARS,
		help="Maximum characters to include from each text file.",
	)
	return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if not args.folder.exists() or not args.folder.is_dir():
        raise SystemExit(f"Folder does not exist: {args.folder}")

    api_key = config_defaults.get("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit("GEMINI_API_KEY is not set in config.py or the environment")

    prompt_template = load_prompt(args.prompt, args.prompt_file)
    prompt_context = {
        "folder_name": args.folder.name,
        "source_file": "emailbody.txt",
        "pdf_attachment": build_pdf_attachment_list(args.folder),
        "email_text": build_email_text(args.folder),
        "pdf_text": build_pdf_text(args.folder),
    }
    full_user_prompt = render_prompt(prompt_template, prompt_context)

    response_text = call_llm_api(
        base_url=args.base_url,
        api_key=api_key,
        model=args.model,
        system_prompt=DEFAULT_SYSTEM_PROMPT,
        user_prompt=full_user_prompt,
        folder=args.folder,
    )

    if args.output is not None:
        args.output.write_text(response_text, encoding="utf-8")

    print(response_text)
    return 0


if __name__ == "__main__":
	raise SystemExit(main())