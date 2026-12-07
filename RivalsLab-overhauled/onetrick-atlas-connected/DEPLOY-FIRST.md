# Publish RivalsLab as a real website

The project is ready to deploy, but it is not publicly hosted yet.

## Render quick setup
- Create a GitHub repository and upload the contents of this folder.
- In Render, choose New + → Web Service → connect the repository.
- Runtime: Python
- Build: `pip install -r requirements.txt`
- Start: `uvicorn app:app --host 0.0.0.0 --port $PORT`
- Deploy. Render gives you an HTTPS `onrender.com` URL.

## Browser auto-run behavior
Opening the deployed site sends a visit check to the backend. If no dataset exists or it is older
than the configured freshness window, the backend starts a refresh. The browser polls while open.
The backend also runs its own scheduled refresh. The Python package and any private API keys stay
on the server, not in the browser.

For data to persist between deploys, attach persistent storage and set `ATLAS_DB` to a file path
on that storage. Keep one backend instance if using the built-in scheduler.
