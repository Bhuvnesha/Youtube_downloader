"""
app.py

Streamlit app to:
- accept a YouTube URL
- download video to ./videos/
- extract title, description, links
- obtain transcript (via youtube_transcript_api) or fallback to description
- summarize text (sumy or fallback)
- generate a Word (.docx) report (python-docx) saved to ./reports/
- store metadata in MySQL

Constraints: No API keys required.
"""

import os
import re
import io
import tempfile
from datetime import datetime

import streamlit as st

# YouTube download libs (pytube is primary; you can swap to yt-dlp if you prefer)
from pytube import YouTube
# Optional fallback (commented): import yt_dlp

# Transcript fetcher (works without Google API key)
from youtube_transcript_api import YouTubeTranscriptApi, TranscriptsDisabled, NoTranscriptFound, CouldNotRetrieveTranscript

# Summarization
from sumy.parsers.plaintext import PlaintextParser
from sumy.nlp.tokenizers import Tokenizer
from sumy.summarizers.lex_rank import LexRankSummarizer

# Word doc
from docx import Document

# MySQL connector (choose mysql-connector or PyMySQL)
import mysql.connector

# NLTK downloads (ensure tokens/stopwords exist)
import nltk

import subprocess
import yt_dlp
import re
import os




# ---- CONFIG: edit these for your environment ----
DB_CONFIG = {
    "host": "localhost",
    "user": "root",
    "password": "",
    "database": "youtube_reports",
    "port": 3306
}

VIDEOS_DIR = "videos"
REPORTS_DIR = "reports"
# Number of sentences to include in summary
SUMMARY_SENTENCES = 5

# -------------------------------------------------

# Ensure directories exist
os.makedirs(VIDEOS_DIR, exist_ok=True)
os.makedirs(REPORTS_DIR, exist_ok=True)

# Ensure NLTK resources
nltk_packages = ["punkt", "stopwords"]
for pkg in nltk_packages:
    try:
        nltk.data.find(f'tokenizers/{pkg}' if pkg == "punkt" else f'corpora/{pkg}')
    except LookupError:
        nltk.download(pkg)

# ------------ Helpers / Modules ------------

def extract_links(description: str):
    """
    Extract all URLs from the video description.
    Returns a list of URLs.
    """
    if not description:
        return []
    # Match http/https links
    links = re.findall(r'(https?://[^\s]+)', description)
    return links

def init_db(conn_config):
    """Create database/table if not exists. Returns connection (opened)."""
    # Connect to MySQL server (may need to connect without database if DB doesn't exist)
    try:
        conn = mysql.connector.connect(**conn_config)
    except mysql.connector.errors.DatabaseError as e:
        # Try connecting without database (to create it)
        tmp_config = conn_config.copy()
        db_name = tmp_config.pop("database", None)
        conn = mysql.connector.connect(**tmp_config)
        cursor = conn.cursor()
        if db_name:
            cursor.execute(f"CREATE DATABASE IF NOT EXISTS `{db_name}` DEFAULT CHARACTER SET 'utf8mb4'")
        conn.commit()
        cursor.close()
        conn.close()
        # reconnect with database
        conn = mysql.connector.connect(**conn_config)

    cursor = conn.cursor()
    # Create table if needed
    create_table_sql = """
    CREATE TABLE IF NOT EXISTS video_reports (
        id INT AUTO_INCREMENT PRIMARY KEY,
        title VARCHAR(1024),
        url VARCHAR(1024),
        filename VARCHAR(1024),
        summary TEXT,
        created_at DATETIME,
        report_path VARCHAR(1024)
    ) CHARACTER SET = utf8mb4;
    """
    cursor.execute(create_table_sql)
    conn.commit()
    cursor.close()
    return conn


def save_metadata(conn, title, url, filename, summary, report_path, thumbnail, links):
    cursor = conn.cursor()
    insert_sql = """
    INSERT INTO video_reports
    (title, url, filename, summary, created_at, report_path, thumbnail, links)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
    """
    cursor.execute(
        insert_sql,
        (title, url, filename, summary, datetime.now(), report_path, thumbnail, links)
    )
    conn.commit()
    cursor.close()


def extract_video_id(youtube_url: str) -> str:
    """
    Extract the video ID from common YouTube URL patterns.
    """
    # common patterns
    patterns = [
        r"(?:v=|\/)([0-9A-Za-z_-]{11}).*",  # v= or /<id>
    ]
    for p in patterns:
        m = re.search(p, youtube_url)
        if m:
            return m.group(1)
    return youtube_url  # fallback: maybe user pasted id already


def download_video_pytube(url: str, out_dir: str = VIDEOS_DIR) -> str:
    """
    Downloads the highest-resolution progressive stream (video+audio) via pytube.
    Returns the filepath.
    """
    yt = YouTube(url)
    title_safe = re.sub(r'[<>:"/\\|?*]', '_', yt.title)[:200]
    stream = yt.streams.filter(progressive=True, file_extension='mp4').order_by('resolution').desc().first()
    if not stream:
        # fallback to any stream
        stream = yt.streams.order_by('resolution').desc().first()
    filename = f"{title_safe}_{yt.video_id}.mp4"
    out_path = os.path.join(out_dir, filename)
    # avoid re-download
    if not os.path.exists(out_path):
        stream.download(output_path=out_dir, filename=filename)
    return out_path, yt.title, yt.description


def extract_links_from_text(text: str):
    """
    Extract https/http/ftp links and bare domain-like links
    """
    url_pattern = r"(https?://[^\s]+)"
    matches = re.findall(url_pattern, text)
    return matches


def fetch_transcript(video_id: str) -> str:
    """
    Try to fetch an English transcript using youtube_transcript_api.
    If multiple languages available, prefer English.
    Returns concatenated transcript text or raises exceptions.
    """
    try:
        # returns a list of dicts with 'text'
        transcript_list = YouTubeTranscriptApi.get_transcript(video_id, languages=['en'])
        # concatenate
        text = " ".join(segment["text"] for segment in transcript_list)
        return text
    except (TranscriptsDisabled, NoTranscriptFound, CouldNotRetrieveTranscript):
        # propagate to caller to handle fallback
        raise


def summarize_text_sumy(text: str, sentences_count: int = SUMMARY_SENTENCES) -> str:
    """
    Use Sumy (LexRank) to summarize text; fallback to first few sentences if input short.
    """
    # guard: ensure there's enough text
    if not text or len(text.split()) < 40:
        return text.strip()

    parser = PlaintextParser.from_string(text, Tokenizer("english"))
    summarizer = LexRankSummarizer()
    summary_sentences = summarizer(parser.document, sentences_count)
    summary = " ".join(str(sentence) for sentence in summary_sentences)
    return summary.strip()

def download_video(url, output_dir="videos"):
    """Download YouTube video with progress bar and return metadata."""
    os.makedirs(output_dir, exist_ok=True)

    # --- Streamlit progress UI ---
    progress_bar = st.progress(0)
    status_text = st.empty()

    try:
        # --- Try pytube first ---
        def on_progress(stream, chunk, bytes_remaining):
            total_size = stream.filesize
            bytes_downloaded = total_size - bytes_remaining
            pct = int(bytes_downloaded / total_size * 100)
            progress_bar.progress(min(pct, 100))
            status_text.text(f"Downloading with pytube... {pct}%")

        yt = YouTube(url, on_progress_callback=on_progress)
        stream = yt.streams.filter(progressive=True, file_extension="mp4").order_by("resolution").desc().first()
        out_path = stream.download(output_path=output_dir)

        progress_bar.progress(100)
        status_text.text("✅ Download complete!")

        return out_path, yt.title, yt.description, yt.thumbnail_url

    except Exception as e:
        status_text.text(f"⚠️ pytube failed: {e}. Falling back to yt-dlp...")

        # --- Fallback: yt-dlp (no fine-grained progress, just start/finish) ---
        ydl_opts = {
            "outtmpl": os.path.join(output_dir, "%(title)s.%(ext)s"),
            "format": "best[ext=mp4]",
            "progress_hooks": [lambda d: ydl_hook(d, progress_bar, status_text)],
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filename = ydl.prepare_filename(info)

        progress_bar.progress(100)
        status_text.text("✅ Download complete!")

        return filename, info.get("title"), info.get("description", ""), info.get("thumbnail")

def ydl_hook(d, progress_bar, status_text):
    """yt-dlp progress hook for Streamlit UI"""
    if d["status"] == "downloading":
        pct = d.get("_percent_str", "0%").replace("%", "").strip()
        try:
            pct_int = int(float(pct))
            progress_bar.progress(min(pct_int, 100))
            status_text.text(f"Downloading with yt-dlp... {pct}")
        except:
            pass
    elif d["status"] == "finished":
        progress_bar.progress(100)
        status_text.text("Finalizing download...")



def create_docx_report(title: str, summary: str, links: list, video_path: str, description: str = "", out_dir: str = REPORTS_DIR) -> str:
    """
    Create a .docx report and return the file path.
    """
    doc = Document()
    doc.add_heading(title, level=1)

    doc.add_heading("Summary", level=2)
    doc.add_paragraph(summary or "No summary available.")

    if links:
        doc.add_heading("Links from Description", level=2)
        for l in links:
            p = doc.add_paragraph()
            # Make links as text (python-docx doesn't create clickable hyperlinks easily without extension).
            p.add_run(l)

    doc.add_heading("Video File", level=2)
    doc.add_paragraph(video_path)

    if description:
        doc.add_heading("Original Description (partial)", level=2)
        # To prevent huge dumps, include only first ~2000 chars
        doc.add_paragraph(description[:2000] + ("\n\n[truncated]" if len(description) > 2000 else ""))

    # safe filename
    safe_title = re.sub(r'[<>:"/\\|?*]', '_', title)[:150]
    filename = f"{safe_title}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.docx"
    out_path = os.path.join(out_dir, filename)
    doc.save(out_path)
    return out_path


# ------------ Streamlit UI ------------
st.set_page_config(page_title="YouTube → Word Report (local)", layout="wide")
st.title("YouTube → Word Report (local-first)")

st.sidebar.title("Navigation")
page = st.sidebar.radio("Go to", ["Home", "History"])

# Add a refresh flag in session state
if "refresh_history" not in st.session_state:
    st.session_state.refresh_history = False


st.markdown("""
This app downloads a YouTube video locally, extracts the transcript/description, summarizes it, generates a Word report, and stores metadata in MySQL.  
_No API keys required._  
""")

if page == "Home":
    # existing code for URL input, download, report generation

    with st.form("download_form"):
        youtube_url = st.text_input("YouTube URL or Video ID", placeholder="https://www.youtube.com/watch?v=...")
        summary_len = st.number_input("Summary sentences", min_value=1, max_value=20, value=SUMMARY_SENTENCES)
        submitted = st.form_submit_button("Download & Generate Report")

    if submitted:
        if not youtube_url.strip():
            st.error("Please enter a YouTube URL or Video ID.")
        else:
            status = st.empty()
            try:
                status.info("Initializing database...")
                conn = init_db(DB_CONFIG)
                status.success("DB ready.")

                status.info("Extracting video ID...")
                video_id = extract_video_id(youtube_url.strip())

                status.info("Downloading video (this may take a while)...")
                try:
                    video_path, title, description, thumbnail  = download_video(youtube_url.strip(), VIDEOS_DIR)
                    links = extract_links(description)
                    links_str = "\n".join(links)  # Store as newline-separated string in DB
                except Exception as e:
                    st.warning(f"pytube failed to download: {e}. Trying to attempt with direct YouTube object...")
                    # If pytube fails, re-raise for now (you could add yt-dlp fallback).
                    raise

                status.success(f"Downloaded: {video_path}")

                # Attempt transcript
                status.info("Attempting to fetch transcript...")
                transcript_text = ""
                try:
                    transcript_text = fetch_transcript(video_id)
                    status.success("Transcript fetched.")
                except Exception:
                    # Fallback to description
                    transcript_text = description or ""
                    status.warning("Transcript not available; using video description for summarization (may be shorter).")

                # Extract links from description
                links = extract_links_from_text(description or "")

                # Summarize
                status.info("Summarizing text...")
                try:
                    summary = summarize_text_sumy(transcript_text or description or "", sentences_count=summary_len)
                except Exception as e:
                    # fallback: use first N sentences via naive split
                    status.warning(f"Sumy summarization failed: {e}. Falling back to first sentences.")
                    sentences = re.split(r'(?<=[.!?]) +', (transcript_text or description or ""))
                    summary = " ".join(sentences[:summary_len]).strip()

                status.success("Summary generated.")

                # Create report
                status.info("Creating .docx report...")
                report_path = create_docx_report(title=title or video_id, summary=summary, links=links, video_path=video_path, description=description or "")
                status.success(f"Report saved: {report_path}")

                # Save metadata
                status.info("Saving metadata to DB...")
                links = extract_links(description)  # returns a list
                links_str = "\n".join(links) if links else ""  # <-- Always a string

                save_metadata(conn,
                              title or video_id,
                              youtube_url.strip(),
                              os.path.basename(video_path),
                              summary,
                              report_path,
                              thumbnail,
                              links_str   # 👈 Ensure
                 )
                status.success("Metadata saved to DB.")

                # Show results & download link
                st.subheader("Result")
                st.write("**Title:**", title)
                st.write("**Local video path:**", video_path)
                st.write("**Report path:**", report_path)
                st.write("**Links found in description:**")
                if links:
                    for l in links:
                        st.write("-", l)
                else:
                    st.write("_No links found in description._")

                st.subheader("Summary")
                st.write(summary)

                # Offer download for DOCX
                with open(report_path, "rb") as f:
                    report_bytes = f.read()
                st.download_button(label="Download .docx report", data=report_bytes, file_name=os.path.basename(report_path), mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document")

                # Optionally allow user to view DB history
                if st.checkbox("Show recent history from DB"):
                    cursor = conn.cursor(dictionary=True)
                    cursor.execute("SELECT id, title, url, filename, created_at, report_path FROM video_reports ORDER BY created_at DESC LIMIT 20")
                    rows = cursor.fetchall()
                    cursor.close()
                    if rows:
                        from pandas import DataFrame
                        df = DataFrame(rows)
                        st.dataframe(df)
                    else:
                        st.write("No history yet.")

                conn.close()

            except Exception as e:
                st.error(f"An error occurred: {e}")
                raise

    st.markdown("---")
    st.markdown("Built for local-first usage: pytube / youtube_transcript_api / sumy / python-docx / MySQL.")
    st.markdown("Would you like me to extend this to support multiple YouTube URLs at once, or export reports in PDF as well?")


def show_history():
    st.header("Download History")
    conn = init_db(DB_CONFIG)
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM video_reports ORDER BY created_at DESC LIMIT 50")
    rows = cursor.fetchall()
    cursor.close()

    if not rows:
        st.info("No history yet.")
    else:
        # Use a placeholder so we can refresh the content dynamically
        placeholder = st.container()

        with placeholder:
            for i, row in enumerate(rows):
                with st.container():
                    cols = st.columns([1, 3])

                    # Left: Thumbnail
                    with cols[0]:
                        if row["thumbnail"]:
                            st.image(row["thumbnail"], use_container_width=True)

                    # Right: Info + actions
                    with cols[1]:
                        st.subheader(row["title"])
                        st.write(f"**Date:** {row['created_at']}")
                        st.write(f"**Summary:** {row['summary'][:200]}...")
                        # Display useful links
                        if row["links"]:
                            st.write("**Useful Links:**")
                            for link in row["links"].split("\n"):
                                st.markdown(f"[🔗 {link}]({link})")

                        col1, col2, col3 = st.columns(3)

                        with col1:
                            st.markdown(f"[▶️ Watch Video]({row['url']})")

                        with col2:
                            if row["report_path"] and os.path.exists(row["report_path"]):
                                with open(row["report_path"], "rb") as f:
                                    st.download_button(
                                        "📄 Download Report",
                                        f,
                                        file_name=os.path.basename(row["report_path"]),
                                        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                        key=f"download_{i}"
                                    )

                        with col3:
                            if st.button("🗑️ Delete", key=f"delete_{i}"):
                                # Delete video file
                                if row["filename"] and os.path.exists(row["filename"]):
                                    os.remove(row["filename"])
                                # Delete report file
                                if row["report_path"] and os.path.exists(row["report_path"]):
                                    os.remove(row["report_path"])
                                # Delete DB entry
                                del_cursor = conn.cursor()
                                del_cursor.execute("DELETE FROM video_reports WHERE id=%s", (row["id"],))
                                conn.commit()
                                del_cursor.close()
                                st.success("Deleted successfully!")

                                # Refresh: re-call show_history immediately
                                conn.close()
                                show_history()
                                return  # Exit current loop to avoid duplicates

    conn.close()


# ---- Page routing ----
if page == "History":
    show_history()



