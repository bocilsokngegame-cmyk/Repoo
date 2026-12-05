# Yuka-chan — Discord Companion & Modern Music Player

Bot pendamping virtual **Yuka-chan** (Bahasa Indonesia kasual, ringan bergaya tsundere) dengan pemutar musik Discord modern per-server. Dirancang siap jalan baik di PC lokal maupun di **Pterodactyl Panel Gratis + GitHub Auto-Pull** tanpa butuh akses `root`/`apt`.

## Fitur Utama

- **Pemisahan Izin Ketat (Dual Authorization)**
  - **Yuka AI & Memory (`core/owner_guard.py`)**: **100% Owner-Only** berdasarkan `OWNER_ID` di `.env`.
  - **Music Controls (`music/permissions.py`)**: Terbuka untuk **semua member server yang berada di voice channel yang sama** dengan Yuka (`/queue` dan `/nowplaying` dapat dilihat semua member di server).
- **Siap Deploy ke Pterodactyl Gratis (Zero-Root Voice)**:
  - `requirements.txt` ringan khusus runtime (tanpa dev tools berat).
  - Membundel fallback FFmpeg statis (`imageio-ffmpeg`) dan otomatis beralih ke `FFmpegOpusAudio` bila container Linux Pterodactyl tidak memiliki `ffmpeg` atau `libopus0` bawaan.
- **Sumber Audio Resmi (Compliant Provider Adapter)**:
  - **Audius REST API v1** (pencarian lagu, link `audius.co`, resolusi stream segar tiap mulai/resume, dan rekomendasi lagu serupa untuk Autoplay — gratis tanpa API key).
  - **Direct / Local Audio** (folder lokal `LOCAL_AUDIO_DIR` dan domain HTTP stream yang diizinkan di `ALLOWED_STREAM_DOMAINS`).
- **Persistensi SQLite & Restart Recovery**: Antrean per-guild, volume, status autoplay, riwayat lagu terbatas, dan penanda lagu yang terputus (`interrupted`) disimpan di `data/yuka.db`.

---

## Cara Deploy ke Server Pterodactyl Gratis + GitHub

1. **Push kode ini ke GitHub** (pastikan `.env` **tidak** ikut ter-upload; `.gitignore` sudah melindunginya):
   ```powershell
   git add .
   git commit -m "Initial Yuka-chan Discord bot"
   git branch -M main
   git remote add origin https://github.com/bocilsokngegame-cmyk/Repoo.git
   git push -u origin main
   ```
2. **Buat Server Python di Panel Pterodactyl**:
   - Pilih Egg **Python** (Python **3.12** direkomendasikan, atau 3.11).
3. **Hubungkan ke GitHub di Tab `Startup` Pterodactyl**:
   - **Git Repo Address (`GIT_ADDRESS`)**: `https://github.com/bocilsokngegame-cmyk/Repoo`
   - **Install Branch (`BRANCH`)**: `main`
   - **Auto Update (`AUTO_UPDATE`)**: `1` *(otomatis `git pull` tiap restart)*
   - **App py file (`PY_FILE` / `APP_PY`)**: `main.py`
   - **Requirements file (`REQUIREMENTS_FILE`)**: `requirements.txt`
   - *(Jika repo GitHub kamu **Private**, isi `USERNAME` GitHub dan Fine-Grained Personal Access Token khusus read-only repo tersebut di `ACCESS_TOKEN`)*
4. **Isi Secret di Tab `Files` Pterodactyl**:
   - Buat file baru bernama `.env` di root `/home/container/.env` (file untracked tidak akan tertimpa `git pull`), lalu isi:
     ```env
     DISCORD_TOKEN=isi_bot_token_kamu
     OWNER_ID=isi_uid_discord_kamu
     OPENAI_API_KEY=isi_api_key_ai_kamu
     OPENAI_BASE_URL=https://api.openai.com/v1
     OPENAI_MODEL=gpt-4o-mini
     ```
5. Klik **Start** di tab **Console** Pterodactyl! Panel akan otomatis pull repo GitHub kamu, install `requirements.txt`, menjalankan migrasi SQLite, dan menyalakan Yuka-chan.

---

## Menjalankan & Menguji di Lokal

```powershell
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\mypy.exe .
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\python.exe main.py
```
