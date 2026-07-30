# PourLog — Python edition

This is a dependency-free Python conversion of the original Express API. It
uses SQLite instead of PostgreSQL and preserves the original HTTP endpoints and
camelCase JSON responses, so the existing React frontend can call it unchanged.

## Run

Python 3.10 or newer is recommended.

```powershell
Copy-Item .env.example .env
python server.py
```

The API starts at `http://localhost:4000`. The database and all tables are
created automatically.

Useful checks:

```powershell
Invoke-RestMethod http://localhost:4000/health
python -m unittest -v
```

## Configuration

`server.py` reads `.env` from this directory, then lets real environment
variables override it:

- `PORT` — HTTP port, default `4000`
- `DATABASE_PATH` — SQLite file, default `pourlog.db`
- `JWT_SECRET` — token-signing secret; change this in production

## Frontend

The supplied React app remains a browser application and therefore remains
JavaScript. Set its API base URL to `http://localhost:4000`; its existing API
calls are compatible with this server.

## Production notes

This implementation is intentionally easy to run and inspect. For internet
deployment, put it behind a production reverse proxy, use HTTPS, set a strong
`JWT_SECRET`, and consider moving the route functions into separate modules.
