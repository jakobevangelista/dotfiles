# Read-only production Postgres through the pgbouncer pod

Verified from Odin on 2026-11-04. The primary Postgres database is reachable
from the `pgbouncer` Deployment in the `inngest` namespace of AWS production
EKS (`arn:aws:eks:us-east-2:836356947314:cluster/main`). The container image
(`edoburu/pgbouncer`) ships `/usr/bin/psql`, and the pod already has the
database credentials, so no extra login is needed beyond `AWS_PROFILE=prod`.

Use this for ad hoc read-only checks, such as confirming a hypothesis against
real rows. It is not authorization to write: production writes need explicit
user approval for the specific statement.

## Find the pod and connection settings

```sh
C=arn:aws:eks:us-east-2:836356947314:cluster/main
AWS_PROFILE=prod kubectl --context $C -n inngest get pods | grep pgbouncer
# Non-secret settings only; never print DB_PASSWORD or the userlist.
AWS_PROFILE=prod kubectl --context $C -n inngest get deploy pgbouncer \
  -o jsonpath='{.spec.template.spec.containers[0].envFrom}{"\n"}'
```

The ConfigMap (`pgbouncer-env-*`) holds `DB_HOST` (PlanetScale Postgres,
`gcp-us-east4-1.pg.psdb.cloud` when verified), `DB_PORT`, `DB_NAME`, and
`DB_USER`. `DB_PASSWORD` comes from a secret as a container env var. Filter
secret-looking keys out when inspecting the ConfigMap, for example with
`jq '.data | with_entries(select(.key|test("PASS|SECRET";"i")|not))'`.

## Run a query

Connect straight to `DB_HOST` with the pod's env vars, forced read-only, with
a statement timeout, and inside a transaction that is rolled back. Pipe the SQL
on stdin so nothing needs quoting inside `sh -c`:

```sh
AWS_PROFILE=prod kubectl --context $C -n inngest exec -i deploy/pgbouncer -- sh -c \
  'PGPASSWORD="$DB_PASSWORD" PGOPTIONS="-c default_transaction_read_only=on" \
   psql "host=$DB_HOST port=$DB_PORT dbname=$DB_NAME user=$DB_USER sslmode=require" \
   -X -A -F, -c "SET statement_timeout=10000" -f -' <<'SQL'
BEGIN READ ONLY;
SELECT count(*) FROM vercel_installations;
ROLLBACK;
SQL
```

- Keep queries narrow: filter by primary key or a small `VALUES` list, and
  aggregate instead of selecting customer data wholesale.
- This shares the pod with live traffic. Avoid long scans; keep the timeout.
- Do not echo or log `$DB_PASSWORD`, and do not copy credentials off the pod.
- The NetActuate and Rackspace clusters were not checked for an equivalent pod.
