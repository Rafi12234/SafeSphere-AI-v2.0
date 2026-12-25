# SafeSphere hackathon demo quickstart

This is the local workflow for demonstrating a real Facebook Page, stored comments/media, Gemini analysis, incident PDFs, human review and a personal Gmail test email.

## What this demo does

1. Connect an authorized Facebook Page and display its posts.
2. Fetch the selected post's full available comment history using Graph API pagination. Text and comment metadata are stored in Neon. Supported image, GIF and video files are captured separately and stored as private authenticated Cloudinary assets.
3. After the owner reviews the stored content and confirms the trial, the local sequential scheduler analyzes saved text and retained media with Gemini.
4. Incident candidates are grouped. The report worker creates private PDF drafts from current retained evidence.
5. The owner reviews each draft and can approve, request corrections or reject it.
6. Only an approved latest report can be packaged and emailed to the configured personal Gmail test inbox after a separate explicit confirmation.

The email is a simulation, not an official cybercrime submission. The current email package attaches the approved PDF; original media stays private in Cloudinary and can be previewed in the app. The PDF records media hashes and assessment details, but does not embed the original video/GIF/image binaries.

## Important limits before the demo

- **Native Windows 10/11 (64-bit) and Linux are supported for the local demo.** Windows uses PyAV's bundled FFmpeg libraries for media decoding and a Windows Job Object for child-process CPU/memory limits. PDF generation uses ReportLab/HarfBuzz and the Windows Nirmala UI Bengali font. You do not need WSL2, a separate FFmpeg install, Pango or GTK for the Windows path.
- On Linux, install Fontconfig and Noto Sans Bengali. PyAV also bundles FFmpeg, so a system FFmpeg install is not required by the media decoder.
- The Windows Job Object and Linux resource limits are defense in depth, not a complete OS sandbox or network-denial boundary. The decoder child receives no app credentials or database/provider clients. Production deployment must still use a non-networked isolated worker container with a read-only filesystem.
- Local OCR and ASR are optional independent signals. Windows OCR is used if Tesseract is on PATH or installed at `C:\Program Files\Tesseract-OCR\tesseract.exe`. ASR additionally requires the separately provisioned local CLI and checksum-verified model. If these local tools are unavailable, their signal status is recorded as unavailable; Gemini's visual-frame analysis can still run.
- Use a controlled Page and inspect the stored comments/media before sending anything to Gemini. The unpaid Gemini route must not receive personal, confidential or sensitive material. Automated email/phone/URL checks are incomplete and are not a privacy guarantee. Review Google's [Gemini API terms](https://ai.google.dev/gemini-api/terms) and your Meta/Page permissions.
- For an unpaid project, the local default is 20 Gemini requests per Pacific day with at least 12 seconds between starts. The actual Google project quota may be lower. A request can be needed for each comment stage and additional media stages. For the demo, use one small post and a manageable number of comments; a post with thousands of comments will not finish its full AI analysis within this trial quota.
- Historical retrieval is paginated until Facebook reports no more comments. Media capture is asynchronous. Expired, unsupported or inaccessible source files are marked unavailable rather than fabricated.
- Images and GIFs are processed through retained frames. Video is analyzed from sampled frames and is explicitly partial. Optional local ASR can produce an unverified transcript from the bounded extracted audio prefix; this is not full continuous video/audio coverage.
- Each incident PDF is bounded to a small evidence set. Larger candidate groups are split across drafts. A post can therefore produce multiple case/report PDFs.
- The current correction workflow records reviewer feedback and creates a new local PDF from the human-edited review note/action. It does not ask Gemini to rewrite factual findings. Original AI assessments remain separate from human corrections.
- A successful email response means the Gmail SMTP server accepted the message; inbox delivery is not independently verified.

## 1. Prepare the machine

Use Python 3.12 and Node 22.

### Windows 10/11 (64-bit)

Open Command Prompt in the repository:

```cmd
cd backend
py -3.12 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
```

No separate FFmpeg, GTK, Pango or WSL2 installation is required for the Windows backend path. Windows 10/11 supplies the Nirmala UI Bengali font used by the PDF renderer.

### Linux

Install the Bengali font packages, then create the environment:

```bash
sudo apt-get update
sudo apt-get install -y fontconfig fonts-noto-core

cd backend
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

In a separate terminal, install frontend dependencies:

```bash
cd frontend
npm ci
```

## 2. Configure one local environment

Copy `backend/.env.example` to `backend/.env`. Fill in:

- Your dedicated Neon PostgreSQL URL and a random `JWT_SECRET` of at least 32 characters.
- The existing Facebook App ID, App Secret, Login Configuration ID and token-encryption key. Set the Meta redirect URI to `http://localhost:3000/api/facebook/callback`.
- Cloudinary cloud name, API key and API secret. The hackathon profile selects private Cloudinary storage automatically.
- One Gemini API key from one eligible unbilled project.
- A Gmail sender address and Gmail App Password. Set `CYBERCRIME_EMAIL` to your personal Gmail test inbox. Use a 16-character Gmail App Password, not your normal Gmail password. Do not commit your real `.env`.

For the full multimodal stored-content trial, set these values only after reviewing the terms, permissions and decoder environment:

```dotenv
SAFESPHERE_PROFILE=hackathon
AI_REAL_PROVIDER=gemini_free
GEMINI_FREE_REAL_CONTENT_ENABLED=true
GEMINI_FREE_TEXT_ONLY=false
GEMINI_MODEL=gemini-3.5-flash-lite
GEMINI_EXPECTED_MODEL_VERSION=gemini-3.5-flash-lite
AI_A2_DECODER_ISOLATION_APPROVED=true
```

Use the exact model ID available to your project. `GEMINI_EXPECTED_MODEL_VERSION` must match the exact `modelVersion` returned by a successful Gemini request; change it if the provider returns a different version. Keep the request/day cap at or below the actual quota shown for your project. The free provider uses the first key only and does not rotate keys to bypass quota.

The text-only mode is not this demo: it disables media capture and email. Do not set `GEMINI_FREE_TEXT_ONLY=true`.

A billing-enabled `GEMINI_PAID_API_KEY` is a separate route. It requires reviewed model registry entries, current prices, scoped transfer approvals and workspace budgets in the database; adding a paid key to `.env` alone does not activate it.

## 3. Prepare the database

Back up and rehearse against a disposable database before using your hackathon database.

For a database that already has the SafeSphere baseline schema:

```bash
cd backend
python -m alembic current
python -m alembic upgrade head
python -m app.database_preflight
```

For a brand-new empty database, first import `database/SafeSphere_AI_Database_Schema_v1.sql`, then stamp only the verified baseline as `0001_baseline`, and run `python -m alembic upgrade head`. Never stamp an unknown or partially migrated database. Do not re-import the baseline into an existing database.

## 4. Start the backend and frontend

From `backend`, with the virtual environment active:

```cmd
python -m app.hackathon --check
python -m app.hackathon
```

On Windows, activate the environment first with `.venv\Scripts\activate.bat`. On Linux, use `source .venv/bin/activate`.

The preflight checks Facebook configuration, the selected Gemini route, Cloudinary configuration, the real worker gates, Gmail trial settings, the platform PDF font/renderer and database readiness. It does not make a live Facebook, Cloudinary, Gemini or SMTP request.

From `frontend` in another terminal:

```bash
npm run dev -- --hostname 127.0.0.1
```

Open [http://localhost:3000](http://localhost:3000) and sign in as the workspace owner.

## 5. Demonstrate the workflow

1. Open Dashboard, connect Facebook and select the authorized Page.
2. Open Settings/Privacy and set the Page's retention period.
3. Open Posts. Select one small post and click **Fetch comments**. Wait until historical ingestion completes. The history job continues through available Graph pages; do not use the bounded update-window action if you want the full history.
4. Wait for media capture to finish. In Saved comments, check that text and supported attachments display from private storage. Unsupported or expired files are shown as unavailable.
5. Click **Start Analysis** for that post. The owner confirmation explicitly covers the already-stored comment text and media. This free trial snapshots saved versions; it does not fetch new comments during analysis and does not monitor future edits.
6. Wait for the sequential workers to finish the text, image, GIF, video and fusion stages. Open **Cases** to review the incident candidates. If there are no supported candidates, the system does not invent a complaint.
7. Open the generated case/report. Preview the exact PDF and evidence. Use **Approve**, **Correct / request new version**, or **Reject**. For corrections, add reviewer feedback, prepare/edit the proposal, save it and confirm creation of a new draft PDF. The new draft must be reviewed again.
8. For an approved latest report, open **Final approval, export and trial email**. Prepare the exact package, approve it with the SafeSphere password, then separately confirm sending to the displayed personal test address. Check the email inbox manually.

## 6. What to say during the demonstration

- Neon stores the comment records, versions, task state, analysis results, incident records and report metadata.
- Cloudinary stores private original media assets. The database stores their scoped asset references, hashes, MIME types and retention metadata.
- Gemini analysis is sequential and tied to the exact saved comment version. The system reports unavailable media and partial video coverage rather than claiming complete evidence.
- AI assessments are preliminary moderation signals, not legal findings. A human must approve the report.
- The final email is only a personal Gmail simulation. It contains the approved PDF, not a direct government submission or a bundle of all original media files.

If the run stalls, inspect the status in Posts and the redacted worker output in the backend terminal. Do not rotate Gemini keys, delete task reservations or retry an ambiguous provider dispatch to force progress.
