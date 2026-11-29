import argparse
import csv
import hashlib
import json
import os
import sys
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse
from urllib.request import Request, urlopen

SOURCE = "https://data.sba.gov/dataset/7a-504-foia"


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.urls.extend(value for key, value in attrs if key == "href" and value)


def open_url(url):
    return urlopen(Request(url, headers={"User-Agent": "SBA-Portfolio-Research/1.0",
                                         "Accept-Encoding": "identity"}), timeout=90)


def discover():
    with open_url(SOURCE) as response:
        parser = Links()
        parser.feed(response.read().decode("utf-8"))
    urls = sorted(set(urljoin(SOURCE, url) for url in parser.urls))
    return [url for url in urls if urlparse(url).hostname == "data.sba.gov"]


def select(urls, token, suffix):
    matches = [url for url in urls if token in url.lower()
               and urlparse(url).path.lower().endswith(suffix)]
    if len(matches) != 1:
        raise ValueError(f"Expected one resource for {token}; found {len(matches)}. "
                         "Inspect the SBA source page before changing the script.")
    return matches[0]


def validate(path, suffix):
    if suffix == ".xlsx":
        with zipfile.ZipFile(path) as book:
            if "xl/workbook.xml" not in book.namelist():
                raise ValueError("Response is not an Excel workbook")
    else:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream)
            columns = next(reader)
            if not {"LoanStatus", "GrossApproval", "ApprovalDate"}.issubset(columns):
                raise ValueError("Unexpected CSV header; source schema may have changed")
            if next(reader, None) is None:
                raise ValueError("CSV contains no data records")


def download(url, folder):
    name = Path(unquote(urlparse(url).path)).name
    target = folder / name
    if target.exists():
        raise FileExistsError(f"Refusing to overwrite existing source: {target}")
    partial = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    size = 0
    last_progress = 0
    print(f"Downloading {name}", flush=True)
    with open_url(url) as response:
        expected = response.headers.get("Content-Length")
        content_type = response.headers.get("Content-Type", "")
        if "text/html" in content_type.lower():
            raise ValueError("Server returned HTML instead of a data file")
        with partial.open("wb") as stream:
            while chunk := response.read(1024 * 1024):
                stream.write(chunk)
                digest.update(chunk)
                size += len(chunk)
                if size - last_progress >= 25 * 1024 * 1024:
                    print(f"  {size / 1024**2:.1f} MiB received", flush=True)
                    last_progress = size
        if expected and size != int(expected):
            raise ValueError(f"Incomplete transfer: expected {expected} bytes, got {size}")
        final_url = response.geturl()
    if not size:
        raise ValueError("Downloaded file is empty")
    validate(partial, target.suffix.lower())
    partial.rename(target)
    print(f"Saved {target} ({size / 1024**2:.2f} MiB)", flush=True)
    return {"filename": name, "source_url": url, "resolved_url": final_url,
            "downloaded_at_utc": datetime.now(timezone.utc).isoformat(),
            "size_bytes": size, "sha256": digest.hexdigest(),
            "content_type": content_type}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-older", action="store_true",
                        help="Also download FY2010-FY2019 loan history")
    parser.add_argument("--dictionary-only", action="store_true")
    parser.add_argument("--list", action="store_true", help="Discover URLs without downloading")
    parser.add_argument("--output-dir", type=Path,
                        default=Path(__file__).resolve().parent.parent / "data" / "raw")
    args = parser.parse_args()
    urls = discover()
    selected = [select(urls, "data_dictionary", ".xlsx")]
    if not args.dictionary_only:
        selected.append(select(urls, "7a_fy2020_present", ".csv"))
        if args.include_older:
            selected.append(select(urls, "7a_fy2010_fy2019", ".csv"))
    if args.list:
        print("\n".join(selected))
        return
    # Each run has its own folder, preserving earlier source snapshots.
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    folder = args.output_dir.resolve() / stamp
    folder.mkdir(parents=True, exist_ok=False)
    manifest = {"source_page": SOURCE, "run_utc": stamp, "status": "in_progress", "files": []}
    manifest_path = folder / "manifest.json"

    def save_manifest():
        temporary = folder / "manifest.json.part"
        temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, manifest_path)

    save_manifest()
    try:
        for url in selected:
            manifest["files"].append(download(url, folder))
            save_manifest()
        manifest["status"] = "complete"
    except (Exception, KeyboardInterrupt) as error:
        manifest["status"] = "failed"
        manifest["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        save_manifest()
    print(f"Manifest: {manifest_path}")


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as error:
        print(f"Download stopped: {error}. Partial files are not complete sources.", file=sys.stderr)
        sys.exit(1)
