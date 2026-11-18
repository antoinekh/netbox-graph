# Local development environment

NetBox runs from source on the host. PostgreSQL and Redis run in Docker.

| Item | Value |
|------|-------|
| NetBox source | `/home/antoine/tools/perso/netbox/netbox` (tag `v4.7.5`) |
| NetBox venv | `/home/antoine/tools/perso/netbox/netbox/venv` (Python 3.13) |
| Demo data | `netbox-demo-data/sql/netbox-demo-v4.7.sql` |
| PostgreSQL 17 | `localhost:5434`, database `netbox`, user `netbox`, password `netbox` |
| Redis 7 | `localhost:6381` |
| Web UI | <http://localhost:8000> (`admin` / `admin`) |

The ports are not the defaults because other local stacks use 5432, 5433, 6380 and 8888.

`dev/configuration.py` is the NetBox configuration. It is symlinked into NetBox:

```bash
ln -sf /home/antoine/tools/perso/netbox/netbox-graph-explorer/dev/configuration.py /home/antoine/tools/perso/netbox/netbox/netbox/netbox/configuration.py
```

## First installation

```bash
cd /home/antoine/tools/perso/netbox/netbox
git checkout v4.7.5
uv venv --python 3.13 venv
sed 's/psycopg\[c,pool\]/psycopg[binary,pool]/' requirements.txt > /tmp/netbox-requirements.txt
VIRTUAL_ENV=$PWD/venv uv pip install -r /tmp/netbox-requirements.txt
VIRTUAL_ENV=$PWD/venv uv pip install -e ../netbox-graph-explorer
VIRTUAL_ENV=$PWD/venv uv pip install netboxlabs-netbox-custom-objects==1.0.0
```

`netboxlabs-netbox-custom-objects` is optional. `dev/configuration.py` enables it, so the demo and the tests cover custom objects. Without it, remove it from `PLUGINS`: the plugin still works, and the custom object tests are skipped.

Then collect the static files once, and again after each NetBox upgrade. The dev server serves the pages without them, but NetBox reads `static/rack_elevation.css` from disk to draw a rack, so a device or rack page fails with `FileNotFoundError` without it:

```bash
cd /home/antoine/tools/perso/netbox/netbox/netbox
../venv/bin/python manage.py collectstatic --no-input
```

`psycopg[binary]` replaces `psycopg[c]` because `psycopg[c]` needs `pg_config` (the `libpq-dev` package) to build.

## Start

```bash
cd /home/antoine/tools/perso/netbox/netbox-graph-explorer/dev
docker compose up -d --wait
cd /home/antoine/tools/perso/netbox/netbox/netbox
../venv/bin/python manage.py runserver 0.0.0.0:8000
```

In a second terminal, the background worker runs the single points of failure job (at start, then every hour):

```bash
cd /home/antoine/tools/perso/netbox/netbox/netbox
../venv/bin/python manage.py rqworker
```

## Stop

Stop `runserver` with Ctrl+C, then:

```bash
cd /home/antoine/tools/perso/netbox/netbox-graph-explorer/dev
docker compose down      # keep the data
docker compose down -v   # delete the data
```

## Load or reload the demo data

This deletes all data in the database.

```bash
cd /home/antoine/tools/perso/netbox/netbox-graph-explorer/dev
docker compose exec -T postgres psql -q -U netbox -d postgres -c "DROP DATABASE IF EXISTS netbox;" -c "CREATE DATABASE netbox OWNER netbox;"
sed -e 's/OWNER TO postgres;/OWNER TO netbox;/' -e "s/set_config('search_path', '', false)/set_config('search_path', 'public', false)/" ../../netbox-demo-data/sql/netbox-demo-v4.7.sql | docker compose exec -T postgres psql -q -U netbox -d netbox -v ON_ERROR_STOP=1 > /dev/null
cd /home/antoine/tools/perso/netbox/netbox/netbox
../venv/bin/python manage.py migrate
../venv/bin/python manage.py shell -c "from users.models import User; u = User.objects.get(username='admin'); u.set_password('admin'); u.save()"
../venv/bin/python manage.py seed_graph_explorer_demo
```

The two `sed` expressions fix the dump on the fly. The dump file is not changed:

- `ALTER SCHEMA public OWNER TO postgres` fails because the role `postgres` does not exist in this container.
- The dump sets an empty `search_path`. A trigger condition on `dcim_devicerole` then cannot find the `ltree` `=` operator.

The cable paths in the dump are complete. If they are empty after a change, run `../venv/bin/python manage.py trace_paths --force`.

## Useful commands

Run them from `/home/antoine/tools/perso/netbox/netbox/netbox`:

```bash
../venv/bin/python manage.py graph_explorer_inventory          # what the data contains, per layer
../venv/bin/python manage.py seed_graph_explorer_demo          # add the demo objects (idempotent)
../venv/bin/python manage.py graph_explorer dmi01-scranton-rtr01
../venv/bin/python manage.py test netbox_graph_explorer --keepdb
```
