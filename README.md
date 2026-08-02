# Sipster

Sipster koosneb kahest Railway teenusest:

- `backend/` — sõltuvusteta Python API ja SQLite andmebaas
- `frontend/` — installitav veebirakendus

## Railway seadistus

### Backend

- Root Directory: `/backend`
- Builder: Dockerfile
- Volume mount path: `/data`
- Variables:
  - `JWT_SECRET` — pikk juhuslik salasõna
  - `DATABASE_PATH=/data/pourlog.db`
- Networking: Generate Domain

### Frontend

- Root Directory: `/frontend`
- Builder: Dockerfile
- Build variable:
  - `NEXT_PUBLIC_API_URL=https://BACKENDI-DOMEEN.railway.app`
- Networking: Generate Domain

Pärast frontendi domeeni avamist saab Sipsteri brauseri menüüst äpina
paigaldada.
