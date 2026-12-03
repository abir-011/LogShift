# LogShift

**A lightweight, containerized log aggregation and monitoring platform built with Django and PostgreSQL.**

LogShift collects structured logs from multiple simulated services, stores them centrally, and provides APIs and a dashboard to search, filter, and monitor application events.

The project demonstrates practical DevOps concepts, including Docker containerization, persistent storage, health checks, automated testing, container registries, cloud infrastructure, and application deployment.

## Features

- Centralized log ingestion through REST APIs.
- Single-event and batch log ingestion.
- Structured logging with a provider-neutral telemetry schema.
- PostgreSQL storage with JSON fields for flexible metadata.
- Log filtering by service, severity, and environment.
- Message search and timestamp-based filtering.
- Paginated log retrieval.
- Individual event lookup using event IDs.
- Dashboard displaying log statistics and recent events.
- Alerting: rules for error rate, missing heartbeats, disk usage and overdue backups, checked every minute by a worker container.
- Database health monitoring.
- Simulated payment, authentication, and order services.
- Automated tests using Django REST Framework.
- Docker Compose-based local deployment.
- AWS EC2 deployment using Docker containers.
- Private Docker image storage using Amazon ECR.
- Persistent PostgreSQL storage using Docker named volumes backed by EBS.

## Architecture

### Local deployment

```text
 payment-service ──┐
 auth-service ─────┼──> Django REST API ───> PostgreSQL
 order-service ────┘           │
                               │
                         Dashboard
                               │
                         Log Explorer
```

### AWS deployment

```text
              Developer Machine
                     |
                Docker Build
                     |
                     v
              Amazon ECR
             (Private Registry)
                     |
                Docker Pull
                     |
                     v
              AWS EC2 Instance
               (Ubuntu 24.04)
                     |
              Docker Compose
                /        \
               /          \
              v            v
        Django +         PostgreSQL
        Gunicorn         Container
              |            |
              |            v
              |       Docker Named
              |          Volume
              |            |
              |            v
              |         AWS EBS
              |
              v
         REST API
              |
              v
          Dashboard
```

The application and database run as separate containers on a single EC2 instance. PostgreSQL uses a Docker named volume backed by the instance's EBS storage, allowing database records to survive container recreation and EC2 stop/start operations.

## Technology Stack

| Component | Technology |
|---|---|
| Backend | Python, Django |
| API | Django REST Framework |
| Database | PostgreSQL 16 |
| Containerization | Docker |
| Container orchestration | Docker Compose |
| Application server | Gunicorn |
| Frontend | HTML, CSS, JavaScript |
| API testing | Postman |
| Automated testing | Django Test Framework |
| Cloud provider | AWS |
| Container registry | Amazon ECR |
| Compute | Amazon EC2 |
| Storage | Amazon EBS (gp3) |
| Operating system | Ubuntu Server 24.04 LTS |
| Instance access | SSH |
| Cloud authentication | AWS IAM roles |

## Project Structure

```text
LogShift/
├── app/
│   ├── config/
│   ├── logs/
│   ├── dashboard/
│   ├── manage.py
│   └── requirements.txt
├── simulated-services/
│   ├── simulate.py
│   ├── traffic.py
│   ├── scenarios.py
│   ├── sender.py
│   └── test_simulator.py
├── docs/
├── Dockerfile
├── docker-compose.yml
├── docker-compose.prod.yml
├── .dockerignore
├── .gitignore
├── .env.example
└── README.md
```

## Getting Started — Local Deployment

### Prerequisites

- Docker Desktop
- Git
- Python 3.11 or later (for running simulated services locally)

### 1. Clone the repository

```bash
git clone https://github.com/abir-011/LogShift.git
cd LogShift
```

### 2. Configure environment variables

Create a `.env` file in the project root using `.env.example` as a reference.

```env
SECRET_KEY=your-local-secret-key
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1

DB_NAME=logshift
DB_USER=logshift_user
DB_PASSWORD=your-local-database-password
DB_HOST=db
DB_PORT=5432
```

Never commit your actual `.env` file or production secrets.

### 3. Build and start containers

```bash
docker compose up -d --build
```

### 4. Apply database migrations

```bash
docker compose exec web python manage.py migrate
```

### 5. Access LogShift

| Component | URL |
|---|---|
| Dashboard | http://localhost:8000/ |
| Health check | http://localhost:8000/health/ |
| Django Admin | http://localhost:8000/admin/ |
| Log ingestion API | http://localhost:8000/api/v1/logs/ |
| Statistics API | http://localhost:8000/api/v1/stats/ |

To create an admin account:

```bash
docker compose exec web python manage.py createsuperuser
```

## AWS Deployment — Phase 2

LogShift was manually deployed to AWS using Amazon EC2 and Amazon ECR.

### Infrastructure configuration

| Component | Configuration |
|---|---|
| AWS Region | Asia Pacific (Sydney) — `ap-southeast-2` |
| EC2 instance | `t3.small` |
| Operating system | Ubuntu Server 24.04 LTS |
| Architecture | x86_64 |
| EBS storage | 12 GiB gp3 |
| Container registry | Amazon ECR |
| Application server | Gunicorn |
| Database | PostgreSQL 16 |
| Deployment | Docker Compose |

### 1. Container image publishing

The application image is built locally and pushed to a private Amazon ECR repository.

> These manual steps describe the original Phase 2 setup. Releases are now automated; see [CI/CD Pipeline](#cicd-pipeline).

ECR repository:

```text
522979904445.dkr.ecr.ap-southeast-2.amazonaws.com/logshift
```

Authenticate Docker with ECR:

```bash
aws ecr get-login-password --region ap-southeast-2 | docker login --username AWS --password-stdin 522979904445.dkr.ecr.ap-southeast-2.amazonaws.com
```

Build the application image:

```bash
docker compose build web
```

Tag the image:

```bash
docker tag logshift-web:latest 522979904445.dkr.ecr.ap-southeast-2.amazonaws.com/logshift:latest
```

Push the image:

```bash
docker push 522979904445.dkr.ecr.ap-southeast-2.amazonaws.com/logshift:latest
```

### 2. EC2 configuration

The EC2 instance runs Docker Engine, Docker Compose, and AWS CLI.

An IAM instance role named `LogShiftEC2ECRRole` provides read-only access to the private ECR repository.

This allows EC2 to authenticate with ECR using temporary IAM credentials instead of storing long-lived AWS access keys on the server.

### 3. Pull the application image on EC2

Authenticate Docker on the EC2 instance:

```bash
aws ecr get-login-password --region ap-southeast-2 | docker login --username AWS --password-stdin 522979904445.dkr.ecr.ap-southeast-2.amazonaws.com
```

Pull the image:

```bash
docker pull 522979904445.dkr.ecr.ap-southeast-2.amazonaws.com/logshift:latest
```

### 4. Production environment configuration

The production deployment uses a separate `.env` file on the EC2 instance.

Important settings:

```env
SECRET_KEY=your-production-secret
DEBUG=False
ALLOWED_HOSTS=YOUR_EC2_PUBLIC_IP,localhost,127.0.0.1

DB_NAME=logshift
DB_USER=logshift_user
DB_PASSWORD=your-strong-production-password
DB_HOST=db
DB_PORT=5432
```

Production secrets are generated separately from local development credentials and are never committed to GitHub.

Restrict access to the environment file:

```bash
chmod 600 ~/LogShift/.env
```

### 5. Start the production deployment

From the deployment directory:

```bash
docker compose -f docker-compose.prod.yml up -d
```

Apply database migrations:

```bash
docker compose -f docker-compose.prod.yml exec web python manage.py migrate
```

Check container status:

```bash
docker compose -f docker-compose.prod.yml ps
```

Check application health:

```bash
curl http://localhost:8000/health/
```

### 6. Production access

The dashboard and APIs are served over HTTPS through a free DuckDNS hostname:

```text
https://YOUR_SUBDOMAIN.duckdns.org/
```

A Caddy container (`logshift-caddy`) terminates TLS with an automatically renewed Let's Encrypt certificate, redirects HTTP to HTTPS, and proxies to Gunicorn. The `web` container's port 8000 is bound to `127.0.0.1` only, so Django is never exposed directly.

| Port | Open to | Purpose |
|---|---|---|
| 80 | Internet | Let's Encrypt validation and redirect to HTTPS |
| 443 | Internet | LogShift over HTTPS |
| 22 | Developer IP (plus the temporary GitHub Actions rule during deploys) | SSH |
| 8000 | Not exposed | Gunicorn, reached by Caddy and the deploy health check |
| 5432 | Not exposed | PostgreSQL |

Production `.env` settings for HTTPS:

```env
LOGSHIFT_DOMAIN=YOUR_SUBDOMAIN.duckdns.org
LOGSHIFT_HTTPS=True
CSRF_TRUSTED_ORIGINS=https://YOUR_SUBDOMAIN.duckdns.org
ALLOWED_HOSTS=YOUR_SUBDOMAIN.duckdns.org,localhost,127.0.0.1
```

Because the EC2 public IP changes after a stop/start, `scripts/duckdns-update.sh` runs from cron at boot and every five minutes to point the hostname at the current IP. The link only works while the instance is running.

### 7. EC2 lifecycle management

Stop the application containers without deleting persistent data:

```bash
docker compose -f docker-compose.prod.yml down
```

Start them again:

```bash
docker compose -f docker-compose.prod.yml up -d
```

Stopping the EC2 instance preserves its EBS-backed database volume. However, its automatically assigned public IPv4 address can change after a stop/start operation.

If the public IP changes:

1. Update `ALLOWED_HOSTS` in the production `.env` file.
2. Recreate the web container to load the updated environment:

```bash
docker compose -f docker-compose.prod.yml up -d --force-recreate web
```

3. Check whether the Security Group's SSH and application inbound rules still match your current public IP.

## API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| POST | `/api/v1/logs/` | Ingest a single log |
| POST | `/api/v1/logs/batch/` | Ingest multiple logs |
| GET | `/api/v1/logs/` | Retrieve logs |
| GET | `/api/v1/logs/<event_id>/` | Retrieve an individual log |
| GET | `/api/v1/stats/` | Retrieve log statistics |
| GET | `/health/` | Check application and database health |

### Supported log filters

The log retrieval endpoint supports:

- `service_name`
- `level`
- `environment`
- `search`
- `start_time`
- `end_time`
- `page`
- `page_size`

Example:

```http
GET /api/v1/logs/?service_name=payment-service&level=ERROR&search=timeout
```

### Example ingestion request

```json
{
  "event_id": "evt-10021",
  "timestamp": "2026-11-05T20:30:12Z",
  "service_name": "payment-service",
  "service_version": "1.2.0",
  "environment": "development",
  "level": "ERROR",
  "event_type": "dependency_failure",
  "operation": "process_payment",
  "message": "Payment gateway timeout",
  "cloud": {
    "provider": "local"
  },
  "log_source": {
    "provider": "simulated"
  },
  "performance": {
    "duration_ms": 5032,
    "status_code": 504,
    "outcome": "failure"
  },
  "correlation": {
    "trace_id": "tr-8f21a9c43d",
    "request_id": "req-10021"
  },
  "attributes": {
    "payment_id": "pay-123"
  },
  "exception": {},
  "raw": {}
}
```

## Simulated Services

One script plays auth, order and payment services that call each other, with shared trace IDs, realistic latency and under 1% errors. It needs only Python.

```bash
python simulated-services/simulate.py                             # normal traffic until Ctrl+C
python simulated-services/simulate.py --scenario payment-outage   # an incident, then recovery
python simulated-services/simulate.py --backfill 7d               # about 4000 past logs, then stop
python simulated-services/simulate.py --dry-run                   # show a sample, send nothing
```

| Scenario | What happens | Default alerts it raises |
|---|---|---|
| `payment-outage` | The payment gateway times out; orders fail with it | Error rate: payment and order |
| `slow-db` | Latency climbs and order queries time out | Error rate: order |
| `bad-deploy` | order-service 2.4.0 ships a bug, then is rolled back | Error rate: order |
| `service-down` | payment-service sends no logs or heartbeats | Service down: payment; error rate: order |
| `traffic-spike` | Six times the traffic, a little slower | None |

An incident starts after 2 minutes and lasts 10 (`--after`, `--duration`). At the default `--rate`, shorter incidents may be too quiet to raise an alert. Stopping the script raises Service down for all three services, as their heartbeats stop.

`LOGSHIFT_URL` or `--url` sets the target and `LOGSHIFT_INGEST_API_KEY` the key; for `localhost:8000` the key is read from `.env` if unset. Any other target, including another local port, asks before sending (`--yes` skips that). Events are batched and retried, so a LogShift restart loses nothing as long as the script keeps running; up to 10,000 events are queued.

Run its tests with `python -m unittest discover -s simulated-services`.

## Alerting

LogShift checks alert rules on its own and opens an alert when one is breached. The design is in [docs/resolve-plan.md](docs/resolve-plan.md).

| Rule type | Fires when | Default rules |
|---|---|---|
| Error rate | ERROR and CRITICAL events reach a share of all events for a service, over a window, with a minimum event count | High error rate (20% over 5 min, at least 10 events), Elevated error rate (10% over 15 min, at least 20 events) |
| Missing heartbeat | A service has sent no heartbeat for a number of seconds | Service down (120 s) |
| Disk usage | The latest disk reading reaches a percentage | Disk filling (85%), Disk almost full (95%) |
| Backup overdue | No good database backup for a number of hours | Backup overdue (26 h) |

- One open alert per rule and service (or disk); the database enforces this.
- An alert resolves itself after two clean checks. It can also be acknowledged or resolved by hand, and every change is kept on its timeline.
- Disk rules ignore readings older than 15 minutes, so stale data neither fires nor resolves an alert.
- The backup rule does nothing until a first backup is recorded, and waits two hours after the server boots for cron to catch up.
- Alerts are handled on the Resolve page (`/resolve/`); admins add and edit rules on its Rules tab.

### The alert worker

The `alerts` container runs the same image as `web` with a different command and checks every rule every 60 seconds (`LOGSHIFT_ALERT_INTERVAL_SECONDS` changes this). Each check holds a PostgreSQL advisory lock, so two workers never check at the same time, and records its result in the alert worker status. The container's health check fails if no check has succeeded for three intervals.

```bash
docker compose logs -f alerts                              # what the worker is doing
docker compose exec web python manage.py evaluate_alerts   # run one check by hand
docker compose exec web python manage.py alert_worker_health
```

`deploy.sh` moves the worker to the new image together with `web`, and back again on rollback.

## Users and Roles

| | Viewer | Admin | Superadmin |
|---|---|---|---|
| Dashboards, logs and alerts; acknowledge, resolve and comment | Yes | Yes | Yes |
| Log Management, alert rules | No | Yes | Yes |
| Users and roles, removing retired services, Django admin | No | No | Yes |

Superadmins manage accounts at `/administration/users/`. Every change is audited, accounts are deactivated rather than deleted, and the last active superadmin can't be removed. Users are not editable in Django admin. Create the first superadmin with `python manage.py createsuperuser`.

A superadmin can remove a service that is Down from its Service Health card. Its logs are kept, its Service down alert is resolved, the removal is audited with the account changes, and it comes back if it sends a heartbeat again.

### Sign-in protection

Five failed sign-ins for a username from one address, or 30 from one address in total, pause sign-in from that address for 15 minutes. A superadmin resetting the password lifts it for that user.

People are signed out when the browser closes and after 8 hours without activity (`LOGSHIFT_SESSION_IDLE_HOURS`; `0` turns it off). Background refreshes don't count as activity.

## Log Retention

The alert worker deletes logs older than 90 days once a day and records each run in Log Management's deletion history. `LOGSHIFT_LOG_RETENTION_DAYS` changes the period; `0` turns it off. `python manage.py apply_retention --dry-run` shows what would go.

## Backups

`scripts/backup-db.sh` uploads a verified `pg_dump` to a private, encrypted, versioned S3 bucket (`terraform/backups.tf`), kept for 30 days.

1. `terraform apply` in `terraform/`, and note the `logshift_backup_bucket` output.
2. On the instance:

   ```bash
   mkdir -p ~/logshift-backup && chmod 700 ~/logshift-backup
   echo 'BACKUP_BUCKET=<the bucket>' > ~/logshift-backup/config && chmod 600 ~/logshift-backup/config
   ~/LogShift/scripts/backup-db.sh --force
   ~/LogShift/scripts/restore-test.sh
   (crontab -l 2>/dev/null | grep -v backup-db.sh; echo '17 * * * * $HOME/LogShift/scripts/backup-db.sh >> $HOME/logshift-backup/backup.log 2>&1') | crontab -
   ```

Cron runs hourly because the instance is sometimes stopped; the script makes at most one backup a day. Run `restore-test.sh` now and then: it restores the newest backup into a throwaway container and never touches the real database.

To restore for real, stop `web` and `alerts`, create an empty database, and run `pg_restore --no-owner` into it. Keep the old database until the restored one is checked.

## Automated Testing

Run the automated test suite inside the web container:

```bash
docker compose exec web python manage.py test logs
```

The current test suite covers:

- Successful single-event ingestion.
- Duplicate event rejection.
- Invalid log-level validation.
- Batch ingestion.
- Batch all-or-nothing behaviour.
- Service-based filtering.
- Individual log retrieval.
- Missing event handling.
- Statistics endpoint.
- Database health endpoint.

## Database Persistence

PostgreSQL data is stored in a named Docker volume:

```yaml
volumes:
  postgres_data:
```

In the AWS deployment, this volume is backed by the EC2 instance's EBS storage.

Persistence was verified by:

- Recreating Docker containers without deleting the named volume.
- Stopping and starting the EC2 instance.
- Confirming that previously ingested production log events remained available.

To restart the database:

```bash
docker compose restart db
```

To recreate the database container while retaining its data:

```bash
docker compose up -d --force-recreate db
```

**Warning:** `docker compose down -v` deletes named volumes and therefore removes the stored database data.

## Security and Cost Considerations

- Production uses `DEBUG=False`.
- Production secrets are kept outside version control.
- EC2 uses an IAM instance role for ECR image pulls.
- PostgreSQL is not publicly exposed.
- SSH and application inbound access are restricted by Security Group rules.
- The deployment avoids managed load balancers, NAT Gateways, RDS, and Kubernetes.
- A monthly AWS budget with notifications is configured.
- EC2 compute charges can be reduced by stopping the instance when it is not in use.
- EBS storage charges continue while the EC2 instance is stopped.
- AWS promotional credits and Free Plan eligibility are subject to account terms and expiry.

## Project Roadmap

- [x] Phase 1 — Local application and Docker Compose setup.
- [x] Phase 2 — Manual AWS deployment using EC2 and ECR.
- [x] Phase 3 — CI/CD automation and Terraform infrastructure.
- [x] Phase 4 — Dashboard redesign, event inspection and service health monitoring.
- [ ] Phase 5 — Migration to Google Cloud Platform.
- [ ] Phase 6 — Optional Kubernetes deployment.

## Learning Objectives

This project demonstrates practical experience with:

- Containerization and container lifecycle management.
- Application and database separation.
- Persistent storage and service health checks.
- REST API development and automated testing.
- Container image building and publishing.
- Amazon ECR and EC2 integration.
- IAM roles and cloud authentication.
- Manual cloud infrastructure provisioning.
- Application deployment and operational troubleshooting.
- Infrastructure cost and security considerations.

---

**LogShift — Centralized logs. Clearer operations.**


## CI/CD Pipeline

LogShift uses GitHub Actions to test the application, publish a Docker image to Amazon ECR, and trigger the deployment on AWS EC2 over SSH.

### Pipeline Architecture

```text
Developer pushes code to GitHub (main)
                |
                v
   GitHub Actions (.github/workflows/ci-cd.yml)
                |
                v
   Run Django tests against PostgreSQL 16
                |
          Tests pass?
                |
                v
        Build Docker image
                |
                v
     Push image to Amazon ECR
   (commit SHA tag + latest tag)
                |
                v
  Check EC2 is running, discover its public IP,
  temporarily allow SSH from the runner IP
                |
                v
   SSH to EC2 and run scripts/deploy.sh
                |
                v
  Pull SHA image -> run migrations -> recreate web
                |
                v
           Health check
           /          \
        Pass          Fail
         |              |
      Success    Roll back to previous image
                |
                v
  Revoke temporary SSH rule (always, on job exit)
```

### Technologies Used

- **GitHub Actions:** Runs automated tests, builds and publishes the Docker image, and triggers deployment.
- **Amazon ECR:** Stores versioned Docker images using Git commit SHA tags and a `latest` tag.
- **Amazon EC2:** Hosts the containerized LogShift application and PostgreSQL database.
- **Docker Compose:** Manages application and database containers.
- **Bash (`scripts/deploy.sh`):** Resolves the latest SHA image, runs migrations, deploys, health-checks and rolls back.

### Deployment Strategy

The pipeline uses a push-based deployment triggered from GitHub Actions.

1. A push to `main` triggers GitHub Actions.
2. Django tests run against a PostgreSQL service.
3. On successful tests, a Docker image is built and pushed to ECR with the commit SHA and `latest` tags.
4. The workflow confirms the EC2 instance is running and discovers its current public IP.
5. It temporarily authorizes SSH from the runner's IP and runs `scripts/deploy.sh` on EC2.
6. `deploy.sh` pulls the SHA-tagged image and runs `python manage.py migrate` in a one-off container. If migrations fail, the running container is left untouched.
7. It recreates only the `web` service and polls `/health/` (12 attempts, 5 seconds apart). If the check fails, it restores the previous image.
8. The temporary SSH rule is revoked when the job exits, whether it succeeded or failed.

### Design Considerations

- SSH ingress for the runner exists only for the duration of the deployment job.
- Deployment locking (`flock`) prevents overlapping deployments.
- PostgreSQL is not recreated during application deployments, preserving database persistence.
- SHA-based image tags provide traceability and make rollback possible.
- Rollback restores the previous application image but does not reverse migrations, so migrations must stay backward-compatible (additive) unless a deliberate expand/contract change is planned.
- The EC2 instance is started and stopped manually to control cost; the workflow fails if the instance is not running.
