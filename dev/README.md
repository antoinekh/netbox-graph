# Local development environment

NetBox runs from source on the host. PostgreSQL and Redis run in Docker.

The commands expect three directories side by side. Each block starts in the plugin directory, `netbox-graph`.

```text
netbox/             NetBox source, tag v4.7.5, with its virtualenv in venv/
netbox-graph/       this repository
netbox-demo-data/   the NetBox demo data
```

| Item | Value |
|------|-------|
| NetBox source | `../netbox` (tag `v4.7.5`) |
| NetBox venv | `../netbox/venv` (Python 3.13) |
| Demo data | `../netbox-demo-data/sql/netbox-demo-v4.7.sql` |
| PostgreSQL 17 | `localhost:5434`, database `netbox`, user `netbox`, password `netbox` |
| Redis 7 | `localhost:6381` |
| Web UI | <http://localhost:8000> (`admin` / `admin`) |

The ports are not the defaults, so this stack can run next to another PostgreSQL or Redis.

`dev/configuration.py` is the NetBox configuration. It is symlinked into NetBox:

```bash
ln -sfn "$PWD/dev/configuration.py" ../netbox/netbox/netbox/configuration.py
```

## First installation

```bash
git clone https://github.com/netbox-community/netbox.git ../netbox
git clone https://github.com/netbox-community/netbox-demo-data.git ../netbox-demo-data
cd ../netbox
git checkout v4.7.5
uv venv --python 3.13 venv
sed 's/psycopg\[c,pool\]/psycopg[binary,pool]/' requirements.txt > /tmp/netbox-requirements.txt
VIRTUAL_ENV=$PWD/venv uv pip install -r /tmp/netbox-requirements.txt
VIRTUAL_ENV=$PWD/venv uv pip install -e ../netbox-graph
VIRTUAL_ENV=$PWD/venv uv pip install netboxlabs-netbox-custom-objects==1.0.0
```

`netboxlabs-netbox-custom-objects` is optional. `dev/configuration.py` enables it, so the demo and the tests cover custom objects. Without it, remove it from `PLUGINS`: the plugin still works, and the custom object tests are skipped.

Then collect the static files once, and again after each NetBox upgrade. The dev server serves the pages without them, but NetBox reads `static/rack_elevation.css` from disk to draw a rack, so a device or rack page fails with `FileNotFoundError` without it:

```bash
cd ../netbox/netbox
../venv/bin/python manage.py collectstatic --no-input
```

`psycopg[binary]` replaces `psycopg[c]` because `psycopg[c]` needs `pg_config` (the `libpq-dev` package) to build.

## Start

```bash
docker compose -f dev/docker-compose.yml up -d --wait
cd ../netbox/netbox
../venv/bin/python manage.py runserver 0.0.0.0:8000
```

In a second terminal, the background worker runs the single points of failure job (at start, then every hour):

```bash
cd ../netbox/netbox
../venv/bin/python manage.py rqworker
```

## Stop

Stop `runserver` with Ctrl+C, then:

```bash
docker compose -f dev/docker-compose.yml down      # keep the data
docker compose -f dev/docker-compose.yml down -v   # delete the data
```

## Load or reload the demo data

This deletes all data in the database.

```bash
docker compose -f dev/docker-compose.yml exec -T postgres psql -q -U netbox -d postgres -c "DROP DATABASE IF EXISTS netbox;" -c "CREATE DATABASE netbox OWNER netbox;"
sed -e 's/OWNER TO postgres;/OWNER TO netbox;/' -e "s/set_config('search_path', '', false)/set_config('search_path', 'public', false)/" ../netbox-demo-data/sql/netbox-demo-v4.7.sql | docker compose -f dev/docker-compose.yml exec -T postgres psql -q -U netbox -d netbox -v ON_ERROR_STOP=1 > /dev/null
cd ../netbox/netbox
../venv/bin/python manage.py migrate
../venv/bin/python manage.py shell -c "from users.models import User; u = User.objects.get(username='admin'); u.set_password('admin'); u.save()"
../venv/bin/python manage.py seed_netbox_graph_demo
```

The two `sed` expressions fix the dump on the fly. The dump file is not changed:

- `ALTER SCHEMA public OWNER TO postgres` fails because the role `postgres` does not exist in this container.
- The dump sets an empty `search_path`. A trigger condition on `dcim_devicerole` then cannot find the `ltree` `=` operator.

The cable paths in the dump are complete. If they are empty after a change, run `../venv/bin/python manage.py trace_paths --force`.

## Useful commands

Run them from the NetBox source directory, `../netbox/netbox`:

```bash
../venv/bin/python manage.py netbox_graph_inventory          # what the data contains, per layer
../venv/bin/python manage.py seed_netbox_graph_demo          # add the demo objects (idempotent)
../venv/bin/python manage.py netbox_graph dmi01-scranton-rtr01
../venv/bin/python manage.py test netbox_graph --keepdb
```
