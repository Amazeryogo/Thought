# Thought
Thought is an open source social media platform project for sharing your thoughts.

## Features:
### 1) Posts (w image support)
The rudimentary system of Thought allows users to publish and edit posts.
### 2) Direct Messaging
For now, Thought only allows Direct Messaging among users, GC capabilities might be added later
### 3) Git Repository Hosting for each user
Thought allows the hosting of Git Repositories, It is a worse off version of Github and depending on my life's circumstances, i might add more features later down the line.

### 4) Study / Quiz (optional)
Upload PDFs, and Thought extracts their text into a local `.txt` file that is used as context when you ask the AI for multiple-choice questions. Generated quizzes are stored so you can retake them, every answer is recorded, and the Analytics page charts correct/wrong answers per topic and over time.
* Needs `pip install openai pypdf` and an OpenRouter key (`OPENROUTER_API_KEY` env var or `openrouterapikey.txt`). Uploading works without a key; generating does not.
* Any OpenAI-compatible API works: set `QUIZ_API_BASE` (e.g. `http://localhost:11434/v1` for a local Ollama), `QUIZ_MODEL` and, if needed, `QUIZ_API_KEY`.
* Quizzes are generated in the background, so slow models don't hit proxy timeouts.
* Files are stored under `QUIZ_PATH` (default `QUIZ/`), the model is set by `QUIZ_MODEL`.
* Turn the whole section off with `QUIZ_ENABLED=0`.

### 5) File sharing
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

### 6) Communities
Public communities anyone can join, or invite-only ones (invites, an invite link, or approved requests). Each has posts, a group chat and shared files. The owner decides what members can do (post, chat, upload, invite, approve requests, moderate, remove members) and can give individual members more.

### 7) Stories and galleries
Post photos and videos to your gallery, group them into named albums on the Gallery page, and share stories that disappear after 24 hours (you can keep one by adding it to your gallery).

### 8) Moderation
A built-in **Thought Moderation Team** account (`ThoughtModTeam`) can't be renamed, banned or blocked. It grants privileges such as reviewing reports, removing content and banning users; each user sees their privileges in Settings. Its password comes from `MODERATION_PASSWORD`, or is generated into `DB/moderation_password.txt` on first start.

Profanity is masked automatically in posts, comments, messages, chats and captions. Slurs, harassment and threats also go to the moderation queue, and profane usernames or community names are refused.

### Email
Password resets and "email me my data" need SMTP settings: `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_DEFAULT_SENDER` (and `MAIL_USE_SSL=true` for port 465). Set `PUBLIC_URL` so emailed links use your public address. Without mail settings, reset links are written to the server log.

#### Thats all for now, if you want to check it out, you can self host it, As I said, depending on my circumstances, i might host it on [Here](http://thought.amazeryogo.in)
