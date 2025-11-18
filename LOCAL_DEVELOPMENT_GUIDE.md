# Local Development Guide

## Prerequisites
- Node.js 18+
- Python 3.11+
- Google Cloud SDK (for optional emulators)
- Firebase CLI (for auth testing)

## Environment Setup
1. Copy `.env.example` variables for the frontend (Vite) into a new `.env` file if needed.
2. Inside `nevis-app/.env` set `PROJECT_ID`, `BUCKET_NAME`, and `REGION`. These values are used when starting the FastAPI service.
3. Provide `GOOGLE_APPLICATION_CREDENTIALS` pointing to a service account key with Storage + Firestore access, or rely on the local mock behavior.

## Frontend
```bash
npm install
npm run dev
```
- Runs Vite on `http://localhost:5173`.
- Mock Firebase auth is activated automatically when no Firebase API key is supplied.
- Global monitoring instrumentation lives in `src/utils/monitoring.js`.

## Backend
```bash
cd nevis-app
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend-production:app --reload
```
- The backend attempts to connect to real GCP services when credentials exist. If connections fail, it logs errors at startup and the `/api/health` endpoint will show a `degraded` status. Check the terminal for detailed error messages.

### OCR & Document AI Setup
1. Authenticate with your GCP project using `gcloud auth application-default login`.
2. In `nevis-app/.env`, provide `PROJECT_ID`, `REGION`, `BUCKET_NAME`, `PROCESSOR_ID`, and `DOCUMENT_AI_LOCATION`.
3. The backend now caches uploaded files in memory when Cloud Storage is unavailable, allowing `/api/extract-text` to function locally.

### Transcription Services
1. The `AudioRecorder` component handles audio uploads. The `/api/transcribe` endpoint now supports multiple audio formats.
2. Ensure `GOOGLE_APPLICATION_CREDENTIALS` points to a service account with Cloud Speech-to-Text API access. If the API is unavailable, the health check will fail and transcription requests will return an error.
3. The backend now dynamically handles audio encoding based on the `Content-Type` header, supporting formats like WAV, FLAC, and OGG.

## Mock Backend Features
- File uploads store metadata locally when Cloud Storage is unavailable.
- Speech/Document AI calls return deterministic placeholder text, allowing full-stack demos without GCP dependencies.
- Audit logging prints to stdout when Firestore or Cloud Logging are missing.

## Development Workflow
1. Create a feature branch.
2. Build UI in Vite, add Zustand actions for new data flows.
3. Implement backend endpoint + validation in FastAPI.
4. Run `npm run test` for vitest coverage and manual QA.
5. Open a PR with screenshots + API output samples.

## Debugging Tips
- Use `?mockAuth=true` query param (or remove Firebase env vars) to use local auth without MFA.
- Check browser console for monitoring events – they help trace session timeouts and API calls.
- Run `uvicorn --reload --log-level debug` to see storage + Firestore operations.
