# 📺 YouTube Video Downloader & Summarizer

A **Streamlit-based web app** to download YouTube videos, generate summaries, extract useful links, and export Word reports — all while saving history in a **MySQL database**.  

---

## ✨ Features
- 🎥 Download YouTube videos locally (`videos/` folder)  
- 📝 Generate text summaries using **NLTK / Sumy**  
- 🔗 Extract useful links from video descriptions  
- 📄 Export Word reports with title, summary, links, and video path  
- 🖼️ View download history with **thumbnails**  
- 🗑️ Delete reports & videos from history  
- 💾 Store metadata in **MySQL**  

---

## 🛠️ Tech Stack
- **Frontend**: [Streamlit](https://streamlit.io/)  
- **Backend**: Python  
- **Database**: MySQL  
- **Libraries**: `pytube`, `yt-dlp`, `nltk`, `sumy`, `python-docx`, `mysql-connector-python`  

---

## 📂 Project Structure
youtube-downloader/
│── app.py # Main Streamlit app
│── requirements.txt # Python dependencies
│── setup.sql # MySQL schema
│── videos/ # Downloaded videos
│── reports/ # Generated Word reports



---

## 🗄️ Database Schema
```sql
CREATE TABLE video_reports (
    id INT AUTO_INCREMENT PRIMARY KEY,
    title VARCHAR(255),
    url TEXT,
    filename VARCHAR(255),
    summary TEXT,
    created_at DATETIME,
    report_path TEXT,
    thumbnail TEXT,
    links TEXT
);
```



## Installation & Usage
1. Clone Repo

git clone https://github.com/<your-username>/Youtube_downloader.git
cd Youtube_downloader

2. Install Requirements

pip install -r requirements.txt

3. Setup Database

Import schema:
mysql -u root -p your_db < setup.sql

Update database credentials inside main.py.

4. Run App
streamlit run app.py

Future Enhancements

📦 Batch download multiple URLs at once

📑 Export reports as PDF

🔍 Advanced NLP summarization models

🌐 Add tags & search in history

📜 License

This project is licensed under the MIT License.

👨‍💻 Author

Developed by Bhuvnesh Anand
 🚀

