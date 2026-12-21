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
* An argument map lays out every reply under a post as for, against, questions and other, and the post shows its strongest support and strongest challenge.

### 10) Issues and pull requests
Each repository has issues and pull requests with comments. Pull requests show their commits and diff, and the owner can merge them (fast-forward or a real merge commit) when there are no conflicts.

### 11) Two-factor login
Turn it on in Settings with any authenticator app (scan the QR code). Signing in then needs a 6-digit code as well as the password. You get 10 one-time recovery codes in case you lose your phone, and moderators who can ban users can also turn it off for an account.

### 12) Feeds and the app
* Public profiles, public communities and hashtags have Atom feeds (look for the feed icon), plus `/feeds/everyone.atom`.
* Thought can be installed to a phone's home screen or as a desktop app. It shows an offline page when the server can't be reached, and can send notifications for replies, follows and messages (turn them on per device in Settings). Notifications need HTTPS, e.g. through a Cloudflare Tunnel.

### 13) Equations
Write an equation between `$$` in a post, with ranges after a semicolon, and hover it (or tap it) to see its plot and what [Lovebomb](https://github.com/Amazeryogo/Lovebomb) found: minimum, maximum, zeros, poles, derivative and the integral over the range.

```
$$ f(x) = sin x / x ; x = -10..10 $$
$$ y = a x^2 - 4 ; x in [-3, 3], a = 2 $$
$$ f(x, y) = sin x cos y ; -pi <= x <= pi, y = -pi..pi $$
```
* A range is `x = a..b`, `x in [a, b]` or `a <= x <= b`; `a = 2` fixes a parameter or a variable. Unset ranges are -5..5 and unset parameters are 1.
* One variable gives a line plot, two give a contour plot. An equation alone on its line is drawn centred.
* Install it with `pip install -r requirements-equations.txt` (the Docker image does this). Without it, equations show as plain text.
* Lovebomb runs in its own process, never in the web server: `EQUATIONS_TIMEOUT` (default 8 seconds) stops a slow equation, `EQUATIONS_MEMORY_MB` (default 1024) caps its memory, and results are kept in `EQUATIONS_PATH` (default `DB/equations`).

### 14) Running the server
Accounts with the **Run the server** privilege (the moderation team account has it) get a **Server** page:
* **Health:** disk space, memory, CPU temperature, load, process memory and how much each kind of data takes up.
* **Backups:** a backup every night at `BACKUP_HOUR` (default 3), keeping the last `BACKUP_KEEP` (default 7) in `BACKUP_PATH` (default `backups/`). Photos and files that didn't change are shared between backups, so each one only adds what's new. You can back up now, download the database as a zip, or restore a backup; restoring saves the current data as a backup first. `BACKUPS=0` turns the nightly backup off.
* **Encrypted backups:** backups (and the second copy) are sealed with AES-256-GCM using a key the server makes the first time, kept in `DB/backup.key`. Save a copy of it (Backups → Show the key): if the disk dies, the backups can't be opened without it. On a new machine, set `BACKUP_KEY` or paste the key on the Backups tab. Without Thought running, `python -m thought.vault decrypt <backup folder> <output folder> --key <key>` opens a backup. File names and sizes aren't hidden. `BACKUP_ENCRYPT=0` turns it off.
* **Second copy:** set `OFFSITE_PATH` to a folder on another disk (a USB drive or a mounted network share; see the commented volume in `docker-compose.yml`) and every backup is copied there too, keeping the last `OFFSITE_KEEP` (default 14).
* **Alerts:** the server emails accounts with this privilege (or `ALERT_EMAIL`, comma-separated) when a backup fails or is more than 30 hours old, the second copy fails, a disk passes `ALERT_DISK_PERCENT` (default 90), or the processor reaches `ALERT_TEMP_C` (default 80). Each problem is emailed at most every 12 hours. The same problems show at the top of the Server page.
* **Sign-ups:** open, invite-only (make invite links with a number of uses and an expiry), approval (an admin approves each new account), or closed. `SIGNUP_MODE` sets the starting mode.

### 15) Posting
* Photos get a short description (alt text) for screen readers, and feeds load small copies (made with `ffmpeg`, `THUMB_WIDTH` default 960) with the full photo a click away. Videos get a still frame as their cover.
* A content warning folds a post behind a "Show" button. Muted words (Settings) fold away other people's posts that use them.
* Posts can be scheduled up to a year ahead; they wait in your drafts until then.

### 16) Community wikis
Every community has a wiki. Members link pages with `[[Page title]]` (or `[[Page title|other words]]`), each page lists what links to it, and every edit is kept: see the history, compare versions, and restore an old one. A page called **Home** shows at the top. Owners can take "Edit wiki" away from members on the Manage page; moderators can delete pages.

### 17) End-to-end encryption
In Settings → Encryption, each person can set a passphrase that locks their journal and direct messages. The browser seals them before sending, so the server, its database files and its backups only hold scrambled text.
* The passphrase unlocks a random key; journal notes are sealed with it (AES-256-GCM). Each person also gets an ECDH P-256 key pair, and two people's keys give their conversation its own key. Messages and story replies are sealed when both people have encryption on; otherwise they're plain, and the chat says so.
* Each browser is unlocked once with the passphrase and stays unlocked until it's locked or signs out. Unlocked keys can't be read out of the browser.
* Conversations show a safety number both people can compare to make sure nobody swapped a key.
* What was written before is sealed when encryption is turned on (messages once both people have it).
* If the passphrase is forgotten, nobody can recover the notes or messages. Starting over deletes the encrypted notes.
* Not encrypted: posts, comments, community chat, post and story shares, and who messages whom and when. Phone notifications only say "sent an encrypted message". Encrypted messages can't be filtered or flagged automatically.
* It needs HTTPS (or `localhost`), because browsers only allow this kind of encryption there. The server sends the code that does the encrypting, so it protects against someone getting the data or backups, not against someone who takes over the running server.

### 18) Your account
* **Download my data** gives a zip of your posts and journal as Markdown, your library as a spreadsheet, your photos, videos and files, and everything else as JSON.
* **Delete my account** removes everything you made. Communities you own pass to their next moderator or member. Comments that have replies stay as "[deleted]".
* **Weekly digest:** an opt-in email with challenges and replies to your posts, the best posts from people you follow, and what's new in your communities. It goes out on `DIGEST_DAY` (default `mon`) after `DIGEST_HOUR` (default 8). Links in it use `PUBLIC_URL`, or else the address an admin last opened the Server page at.

Journal notes also resurface on the Journal page: notes from this day in earlier years, an old note to revisit, and notes that aren't linked to anything yet.

### 19) Library
A private catalogue of the books you own, on the Library page. Scan the barcode on the back of a book with your phone or webcam, a photo of it, or a USB or Bluetooth scanner, and the title, authors, publisher, pages, genre and cover are filled in from [Open Library](https://openlibrary.org). You can also type an ISBN, or add a book by hand.
* Put books in folders, search as you type, sort the shelf, and see how many books of each genre you have.
* Export everything as CSV or JSON. It's also in **Download my data**, and goes when you delete your account.
* Only you can see your library. Open Library is sent the ISBN and nothing about you. The first time a cover is shown your browser may load it from there; after that Thought uses its own copy, kept in `COVERS_PATH` (default `DB/covers`; not backed up, because covers are downloaded again when they're needed).
* Browsers only allow the camera over HTTPS (or on `localhost`).

### Email
Password resets and "email me my data" need SMTP settings: `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_DEFAULT_SENDER` (and `MAIL_USE_SSL=true` for port 465). Set `PUBLIC_URL` so emailed links use your public address. Without mail settings, reset links are written to the server log.

### Running it
Thought needs only Python 3.11+, Flask and gunicorn (`pip install -r requirements.txt`), plus `git` for repositories. `ffmpeg` is optional (video avatars, and the small copies of photos; without it feeds load the full photos).

The database is a small server written in C (`native/thoughtdb.c`); hot paths in the app (Markdown, search, database encoding) use a C extension (`native/_fast.c`). Docker builds both. `run.sh` builds them with `gcc`, which is required; without it the app code falls back to plain Python, but the database needs the C build.

`WORKERS` and `THREADS` set gunicorn's processes and threads (default 2 and 8). On a Raspberry Pi Zero W use `WORKERS=1 THREADS=4`.

#### Thats all for now, if you want to check it out, you can self host it, As I said, depending on my circumstances, i might host it on [Here](http://thought.amazeryogo.in)
