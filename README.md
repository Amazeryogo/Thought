# Thought
Thought is an open source social media platform project for sharing your thoughts.

## Features:
### 1) Posts (w image support)
The rudimentary system of Thought allows users to publish and edit posts.
### 2) Direct Messaging
For now, Thought only allows Direct Messaging among users, GC capabilities might be added later
### 3) Git Repository Hosting for each user
Thought allows the hosting of Git Repositories, It is a worse off version of Github and depending on my life's circumstances, i might add more features later down the line.

### 4) File sharing
Upload PDFs and other files (images, audio, video, text, Office documents, archives) on the Files page and share each one with its own link:
* **Private** – only you can open it.
* **Protected** – anyone with the link and the password you set.
* **Public** – anyone with the link, no account needed.

PDFs, images, audio, video and text preview in the browser. You can rename files, change who can open them, and make a new link so the old one stops working.
* Files are stored under `FILES_PATH` (default `FILES/`).
* `FILES_MAX_MB` sets the per-file limit (default 2048).

### Big uploads
The gallery and Files pages take hundreds of files and many gigabytes in one go. Each file goes up in 32 MB pieces, so uploads get past proxy limits (like Cloudflare's 100 MB), show progress, and pick up where they left off if the connection drops.
* Each person gets one storage allowance shared by their gallery and their files: `STORAGE_QUOTA_MB` (default 2048).
* `GALLERY_MAX_MB` (default 2048) limits one photo or video; `STORY_MAX_MB` (default 1024) one story; `GROUP_FILES_QUOTA_MB` (default 2048) each community's files.
* Uploads stop while the server has less than `DISK_RESERVE_MB` (default 1024) free.

### 5) Communities
Public communities anyone can join, or invite-only ones (invites, an invite link, or approved requests). Each has posts, a group chat and shared files. The owner decides what members can do (post, chat, upload, invite, approve requests, moderate, remove members) and can give individual members more.

### 6) Stories and galleries
Post photos and videos to your gallery, group them into named albums on the Gallery page, and share stories that disappear after 24 hours (you can keep one by adding it to your gallery).

### 7) Moderation
A built-in **Thought Moderation Team** account (`ThoughtModTeam`) can't be renamed, banned or blocked. It grants privileges such as reviewing reports, removing content and banning users; each user sees their privileges in Settings. Its password comes from `MODERATION_PASSWORD`, or is generated into `DB/moderation_password.txt` on first start.

Profanity is masked automatically in posts, comments, messages, chats and captions. Slurs, harassment and threats also go to the moderation queue, and profane usernames or community names are refused.

### 8) Journal
A private notebook. Link notes with `[[Note title]]`; each note lists the notes that link back to it, links to missing notes offer to create them, and renaming a note fixes the links. Any note can become a draft post.

### 9) Ideas, not just posts
* Replies are typed: comment, supports, challenges, question or evidence.
* Posts can carry a confidence (how sure you are), quote another post, or be sent to someone in a DM.
* Each post shows related thoughts, and search ranks posts by what they're about rather than exact words.

### 10) Issues and pull requests
Each repository has issues and pull requests with comments. Pull requests show their commits and diff, and the owner can merge them (fast-forward or a real merge commit) when there are no conflicts.

### Email
Password resets and "email me my data" need SMTP settings: `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_DEFAULT_SENDER` (and `MAIL_USE_SSL=true` for port 465). Set `PUBLIC_URL` so emailed links use your public address. Without mail settings, reset links are written to the server log.

### Running it
Thought needs only Python 3.11+, Flask and gunicorn (`pip install -r requirements.txt`), plus `git` for repositories. `ffmpeg` is optional (video avatars).

The database is a small server written in C (`native/thoughtdb.c`); hot paths in the app (Markdown, search, database encoding) use a C extension (`native/_fast.c`). Docker builds both. `run.sh` builds them with `gcc`, which is required; without it the app code falls back to plain Python, but the database needs the C build.

`WORKERS` and `THREADS` set gunicorn's processes and threads (default 2 and 8). On a Raspberry Pi Zero W use `WORKERS=1 THREADS=4`.

#### Thats all for now, if you want to check it out, you can self host it, As I said, depending on my circumstances, i might host it on [Here](http://thought.amazeryogo.in)
