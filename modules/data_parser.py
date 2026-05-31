from __future__ import annotations

import argparse
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any
import unicodedata

from bs4 import BeautifulSoup

try:
	import fitz  # type: ignore
except ImportError:  # pragma: no cover - fallback for newer PyMuPDF packaging
	import pymupdf as fitz  # type: ignore


DEFAULT_INPUT_DIR = Path(__file__).resolve().parent / "Data"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "parsed_output"
FOLDER_NAME_PATTERN = re.compile(r"^\d+$")


def read_text_with_fallback(file_path: Path) -> str:
	for encoding in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
		try:
			return file_path.read_text(encoding=encoding)
		except UnicodeDecodeError:
			continue
	return file_path.read_text(encoding="utf-8", errors="replace")


def normalize_whitespace(value: str) -> str:
	value = value.replace("\r", "\n")
	value = re.sub(r"[ \t\f\v]+", " ", value)
	value = re.sub(r"\n{3,}", "\n\n", value)
	return value.strip()


def extract_html_payload(html_path: Path) -> dict[str, Any]:
	html_text = read_text_with_fallback(html_path)
	soup = BeautifulSoup(html_text, "lxml")

	for tag in soup(["script", "style", "noscript"]):
		tag.decompose()

	body = soup.body or soup
	text_lines = []
	for raw_line in body.get_text("\n").splitlines():
		cleaned_line = normalize_whitespace(raw_line)
		if cleaned_line:
			text_lines.append(cleaned_line)

	links = []
	for anchor in soup.find_all("a", href=True):
		link_text = normalize_whitespace(anchor.get_text(" ", strip=True))
		links.append({"text": link_text, "href": anchor["href"]})

	images = []
	for image in soup.find_all("img"):
		images.append(
			{
				"src": image.get("src"),
				"alt": image.get("alt", ""),
				"width": image.get("width"),
				"height": image.get("height"),
			}
		)

	headline = ""
	for line in text_lines:
		if len(line) < 4:
			continue
		lowered = line.lower()
		if lowered.startswith(("dear client", "please find attached", "summary", "union bancaire privée")):
			continue
		headline = line
		break

	text = normalize_whitespace("\n".join(text_lines))
	return {
		"path": str(html_path),
		"headline": headline,
		"text": text,
		"line_count": len(text_lines),
		"character_count": len(text),
		"links": links,
		"images": images,
	}


def extract_pdf_text(pdf_path: Path) -> dict[str, Any]:
	document = fitz.open(pdf_path)
	page_texts: list[str] = []
	for page_number, page in enumerate(document, start=1):
		page_text = normalize_whitespace(page.get_text("text"))
		page_texts.append(f"--- Page {page_number} ---\n{page_text}".rstrip())

	metadata = {}
	try:
		metadata = {key: value for key, value in (document.metadata or {}).items() if value}
	finally:
		document.close()

	text = normalize_whitespace("\n\n".join(page_texts))
	return {
		"path": str(pdf_path),
		"page_count": len(page_texts),
		"character_count": len(text),
		"text": text,
		"metadata": metadata,
		"page_texts": page_texts,
	}


def clean_for_llm(text: str) -> str:
	# Unicode normalize to NFKC and replace replacement chars
	text = unicodedata.normalize("NFKC", text)
	text = text.replace("�", "'")
	
	# Remove PDF page markers and common reply separators, strip quoted lines
	text = re.sub(r"^--- Page \d+ ---\n?", "", text, flags=re.M)
	text = re.sub(r"^-----Original Message-----.*$", "", text, flags=re.M | re.S)
	text = re.sub(r"^On .* wrote:\s*", "", text, flags=re.M)
	
	# Remove typical email header lines
	text = re.sub(r"^(From:|Sent:|To:|Subject:).*$", "", text, flags=re.M)
	
	# Remove quoted lines starting with '>'
	text_lines = [line for line in text.splitlines() if not line.strip().startswith(">")]
	text = "\n".join(text_lines)
	
	# Collapse multiple blank lines and normalize whitespace
	text = normalize_whitespace(text)
	return text


def resolve_local_assets(folder: Path, html_payload: dict[str, Any]) -> list[dict[str, Any]]:
	resolved_assets: list[dict[str, Any]] = []
	local_candidates = {
		path.name.lower(): path
		for subfolder in (folder / "inline", folder / "thumbs")
		if subfolder.exists()
		for path in subfolder.iterdir()
		if path.is_file()
	}

	for image in html_payload["images"]:
		source = image.get("src") or ""
		filename = Path(source).name.lower() if source else ""
		resolved_path = local_candidates.get(filename)
		resolved_assets.append(
			{
				**image,
				"resolved_path": str(resolved_path) if resolved_path else None,
			}
		)

	return resolved_assets


def move_local_assets(folder: Path, output_folder: Path) -> list[str]:
	moved_paths: list[str] = []
	for subfolder_name in ("inline", "thumbs"):
		source_subfolder = folder / subfolder_name
		if not source_subfolder.exists():
			continue

		destination_subfolder = output_folder / subfolder_name
		destination_subfolder.mkdir(parents=True, exist_ok=True)

		for source_path in source_subfolder.iterdir():
			if not source_path.is_file():
				continue

			destination_path = destination_subfolder / source_path.name
			if destination_path.exists():
				destination_path.unlink()
			shutil.move(str(source_path), str(destination_path))
			moved_paths.append(str(destination_path))

	return moved_paths


def copy_pdf_files(folder: Path, output_folder: Path) -> list[str]:
	copied_paths: list[str] = []
	for source_path in sorted(folder.glob("*.pdf")):
		if not source_path.is_file():
			continue

		destination_path = output_folder / source_path.name
		if destination_path.exists():
			destination_path.unlink()
		shutil.copy2(source_path, destination_path)
		copied_paths.append(str(destination_path))

	return copied_paths


@dataclass(slots=True)
class FolderResult:
	folder_id: str
	folder_path: str
	html: dict[str, Any] | None
	pdfs: list[dict[str, Any]]


def process_folder(folder: Path, output_root: Path) -> FolderResult:
	folder_output = output_root / folder.name
	folder_output.mkdir(parents=True, exist_ok=True)
	copy_pdf_files(folder, folder_output)

	html_path = folder / "emailbody.html"
	html_payload: dict[str, Any] | None = None
	if html_path.exists():
		html_payload = extract_html_payload(html_path)
		html_payload["resolved_images"] = resolve_local_assets(folder, html_payload)

	moved_images = move_local_assets(folder, folder_output)
	if html_payload is not None:
		html_payload["moved_images"] = moved_images

	pdf_payloads: list[dict[str, Any]] = []
	for pdf_path in sorted(folder.glob("*.pdf")):
		pdf_payload = extract_pdf_text(pdf_path)
		pdf_text_path = folder_output / f"{pdf_path.stem}.txt"
		cleaned_pdf_text = clean_for_llm(pdf_payload["text"])
		pdf_text_path.write_text(cleaned_pdf_text, encoding="utf-8")
		pdf_payload["text_path"] = str(pdf_text_path)
		pdf_payloads.append(pdf_payload)

	if html_payload is not None:
		cleaned_html = clean_for_llm(html_payload["text"])
		(folder_output / "emailbody.txt").write_text(cleaned_html, encoding="utf-8")

	result = FolderResult(
		folder_id=folder.name,
		folder_path=str(folder),
		html=html_payload,
		pdfs=pdf_payloads,
	)
	return result


def parse_folder(folder: Path, output_dir: Path) -> FolderResult:
	if not folder.exists() or not folder.is_dir():
		raise SystemExit(f"Folder does not exist: {folder}")

	if not FOLDER_NAME_PATTERN.match(folder.name):
		raise SystemExit(f"Folder must be a numbered data folder: {folder}")

	output_dir.mkdir(parents=True, exist_ok=True)
	return process_folder(folder, output_dir)


def parse_all(input_dir: Path, output_dir: Path) -> list[FolderResult]:
	if not input_dir.exists() or not input_dir.is_dir():
		raise SystemExit(f"Input directory does not exist: {input_dir}")

	output_dir.mkdir(parents=True, exist_ok=True)
	results: list[FolderResult] = []
	for folder in sorted(input_dir.iterdir()):
		if folder.is_dir() and FOLDER_NAME_PATTERN.match(folder.name):
			results.append(process_folder(folder, output_dir))

	return results


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(
		description="Parse all numbered research folders in the data directory into cleaned outputs."
	)
	parser.add_argument(
		"--input-dir",
		type=Path,
		default=DEFAULT_INPUT_DIR,
		help="Directory containing the numbered data folders to parse.",
	)
	parser.add_argument(
		"--output-dir",
		type=Path,
		default=DEFAULT_OUTPUT_DIR,
		help="Where the cleaned text outputs should be written.",
	)
	return parser


def main() -> int:
	parser = build_parser()
	args = parser.parse_args()

	results = parse_all(args.input_dir, args.output_dir)
	print(f"Processed {len(results)} folders into {args.output_dir}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
