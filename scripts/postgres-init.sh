#!/bin/bash
set -euo pipefail

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --set ON_ERROR_STOP=1 <<'SQL'
\getenv app_password APICIUS_DB_PASSWORD
CREATE ROLE kbju LOGIN PASSWORD :'app_password';
ALTER DATABASE kbju OWNER TO kbju;
SQL
