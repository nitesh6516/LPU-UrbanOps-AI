# LPU UrbanOps AI — Smart City Digital Twin & AWS Cloud Command Center

**Tagline:** *Intelligence Meets Infrastructure*

An enterprise-grade Smart Campus Digital Twin & Hybrid Cloud DevOps platform for **Lovely Professional University (LPU)**. It combines a geo-aligned 72-block 3D Three.js campus simulation, real-time WebSocket IoT telemetry, dual AI anomaly detection (Isolation Forest & Local Outlier Factor), Nagios Core service monitoring, and an authenticated **AWS Cloud Command Center** powered by **Boto3** and **Terraform**.

---

## System Architecture

```mermaid
flowchart LR
    UI["React + Vite + Three.js Frontend\n(Dark/Light Mode, 3D Campus Twin,\nAWS Cloud Command Center)"] -->|JWT Bearer + REST / WS| API["FastAPI Backend (Python)\nAuth, Telemetry WS, ML Engine,\nBoto3 AWS Service Layer"]
    API -->|Local State| DB[("SQLite DB\nSegments & Telemetry")]
    API -->|Simulation Mode $0.00| SIM["Local Simulator &\nJSON S3 Archive Store"]
    API -->|Live AWS Mode Boto3 SDK| STS["AWS STS / IAM\nLeast-Privilege Auth"]
    STS --> EC2["Amazon EC2\nInstances & 2/2 Status Checks"]
    STS --> S3["Amazon S3 (AES256)\nsensor-data/, reports/,\nhistorical-monitoring/"]
    STS --> CW["Amazon CloudWatch\nCPU/Net Metrics, Alarms, Logs"]
    TF["Terraform IaC (terraform/)\nVPC, Subnets, SG, IAM, S3, EC2"] -.->|Manual Provisioning Only| EC2
    NAG["Nagios Core + NRPE\n(monitoring/nagios/)"] -->|Port 5666 & /api/health| EC2
```

### Security Boundary
- **Zero AWS keys in React:** The frontend never reads `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, or `boto3` secrets. All cloud queries flow through authenticated `/api/aws/*` endpoints protected by Bearer JWT (`get_current_user`).
- **Default Cost Guard:** `AWS_MODE` defaults to `simulation` so running or demoing the app makes **zero** paid AWS API requests unless you explicitly toggle **Live AWS Mode**.

---

## Key Capabilities

1. **AWS Cloud Command Center (`/aws-cloud`)**
   - Dedicated sidebar section in `Sidebar.tsx` with responsive drawer and Dark/Light theme support.
   - **Live AWS Mode vs Simulation Mode:** Clear pill switcher with cost-guard banner and auto-refresh disabled in Live Mode to prevent accidental polling fees.
   - **EC2 Fleet Monitoring:** Instance ID, Name/Role tags, instance type, region/AZ, state (`running`/`stopped`), VPC/IP details, AWS 2/2 status checks, and derived server health.
   - **Amazon S3 Data Lake Integration:** Inspect bucket security posture (`SSE-AES256`, Public Access Block), filter prefixes (`sensor-data/`, `reports/`, `historical-monitoring/`), export live campus telemetry/reports with one click, and preview stored JSON payloads.
   - **Amazon CloudWatch & Logs:** Real-time SVG graphs for `CPUUtilization (%)` (with 80% threshold indicator) and `NetworkIn` / `NetworkOut` (MB), alarm state monitoring (`OK` / `ALARM`), and filterable application logs (`INFO` / `WARN` / `ERROR`).
   - **Hybrid Nagios Core Parity & Deployment Logs:** Preserves Nagios Core HTTP/NRPE health checks (`monitoring/nagios/lpu_urbanops_aws.cfg`) alongside audit logs and Terraform plan inventory.

2. **Preserved Smart-Campus Platform**
   - **3D Campus Digital Twin (`/campus`):** Geo-aligned 72-block LPU campus, 9 AM–5 PM classroom schedule, roaming students, EV carts on roads, traffic signals, helipads, GT Road highway, railway station, and `iviewd` 360° tour launcher.
   - **Command Center, Live Telemetry & AI Anomalies:** WebSocket streaming (`ws://localhost:8000/api/telemetry/ws`), Isolation Forest & LOF anomaly training (`backend/app/api/models.py`, `lof.py`) with pure-Python statistical fallbacks.

---

## Repository Layout

```text
lpu-urbanops-ai/
├── .env.example                                  # Safe env template (copy to .env)
├── .gitignore                                    # Blocks .env, .aws/, *.pem, *.tfstate, *.tfvars
├── netlify.toml                                  # Netlify SPA & build configuration
├── docker-compose.yml                            # Local container orchestration
├── backend/
│   ├── requirements.txt                          # FastAPI, SQLAlchemy, scikit-learn, boto3
│   └── app/
│       ├── main.py                               # FastAPI entrypoint, DB seed, AWS & telemetry routers
│       ├── api/aws.py                            # JWT-protected /api/aws/* endpoints
│       ├── schemas/aws.py                        # Typed Pydantic v2 AWS & DevOps schemas
│       └── services/
│           ├── auth.py                           # Bcrypt + HS256 JWT + get_current_user
│           └── aws_service.py                    # Boto3 SDK client + Simulation Mode engine
├── frontend/
│   ├── public/_redirects                         # Netlify pushState fallback
│   └── src/
│       ├── pages/AwsCommandCenter.tsx            # AWS Cloud Command Center UI
│       ├── components/{Sidebar,Header,StatCard}.tsx
│       ├── services/api.ts                       # Typed REST client (no AWS credentials)
│       └── three/                                # Three.js LPU 72-block 3D Digital Twin
├── infrastructure/iam/
│   ├── urbanops-backend-least-privilege-policy.json
│   ├── ec2-instance-trust-policy.json
│   └── README.md
├── monitoring/nagios/
│   └── lpu_urbanops_aws.cfg                      # Nagios Core host & NRPE checks
└── terraform/
    ├── versions.tf, variables.tf, outputs.tf
    ├── vpc.tf, security_groups.tf, iam.tf, s3.tf, ec2.tf
    └── terraform.tfvars.example
```

---

## Secure Credential Configuration

1. **Copy the environment template** (never commit `.env`):
   ```bash
   cp .env.example backend/.env
   ```
2. **Choose ONE secure AWS authentication method (for Live AWS Mode only):**
   - **Recommended on EC2 (Zero Static Keys):** Attach the Terraform-created IAM Instance Profile (`aws_iam_instance_profile.urbanops_ec2`). Leave `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` empty so Boto3 retrieves short-lived IMDSv2 tokens automatically.
   - **Recommended Local Dev (AWS CLI Profile / SSO):**
     ```bash
     aws configure --profile urbanops-dev
     ```
     Set `AWS_PROFILE=urbanops-dev`, `AWS_MODE=live`, `AWS_REGION=ap-south-1`, and `AWS_S3_BUCKET=<your-existing-bucket>` inside `backend/.env`.
   - **Least Privilege Policy:** Attach `infrastructure/iam/urbanops-backend-least-privilege-policy.json` (replacing `REPLACE_WITH_YOUR_URBANOPS_BUCKET` and `REPLACE_WITH_ACCOUNT_ID`). S3 `GetObject`/`PutObject` is restricted strictly to `sensor-data/*`, `reports/*`, and `historical-monitoring/*`.
   - **GitHub Protection:** `.gitignore` blocks `.env`, `.env.*` (except `!.env.example`), `.aws/`, `*.pem`, `*.key`, `*.tfstate*`, and `*.tfvars` (except `!terraform/terraform.tfvars.example`).

---

## Local & Cloud Deployment Instructions

### 1. Run Locally (Backend + Frontend)
**Backend (PowerShell on Windows / FastAPI + Boto3):**
```powershell
cd backend
.\.venv\Scripts\activate
$env:DISABLE_SQLALCHEMY_CEXT="1"
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

**Frontend (Vite + React + Three.js):**
```powershell
cd frontend
npm install
npm run dev
```
- Open `http://localhost:5173` (Demo operator login: `admin` / `admin123`, or register a new user).
- Navigate to **AWS Cloud Command Center** in the left sidebar (`/aws-cloud`).

### 2. Build Frontend for Netlify
```bash
cd frontend
npm run build
```
`netlify.toml` and `frontend/public/_redirects` handle SPA fallback routing (`/* -> /index.html 200`). Set `VITE_API_BASE_URL` in Netlify environment variables to your public FastAPI URL.

### 3. Provision AWS Infrastructure with Terraform (Manual Approval Only)
> **Cost Warning:** Terraform will create real AWS resources (`t3.micro` EC2, VPC, CloudWatch alarms/logs, S3 bucket). Only run `terraform apply` when you intentionally want to provision cloud resources and remember to run `terraform destroy` afterwards.

```bash
cd terraform
cp terraform.tfvars.example terraform.tfvars
# Edit terraform.tfvars (e.g., restrict allowed_api_cidr to your IP/32)

terraform init
terraform fmt -check
terraform validate
terraform plan -out=tfplan
terraform apply tfplan
```
Copy the printed `s3_bucket_name` and `cloudwatch_log_group_name` outputs into `backend/.env` when switching to **Live AWS Mode**.

---

## Testing & Verification Procedures

1. **Backend & AWS SDK Verification:**
   - Health check: `GET http://localhost:8000/api/health` -> `{"status":"ok"}`
   - Authenticate: `POST /api/auth/login` with `admin` / `admin123` to obtain a Bearer JWT.
   - Simulation Mode check: `GET /api/aws/overview?mode=simulation` -> returns 4 simulated EC2 nodes, 12 CloudWatch metric points, alarms, logs, S3 objects, Nagios checks, and Terraform summary (`$0.00`).
   - Live Connection Diagnostics: Click **Test Connection** in `/aws-cloud` (`POST /api/aws/test-connection`) to verify `Boto3`, `STS`, `EC2`, `S3`, and `CloudWatch Logs` status with latency and remediation hints.
   - S3 Archive Test: Click **Archive Sensor Data** or **Save Infra Report** (`POST /api/aws/s3/archive`) and click **JSON** to inspect the exported payload.
2. **Frontend Verification:**
   ```bash
   cd frontend
   npx tsc --noEmit
   npm run build
   ```
3. **Live Error Handling Verification:**
   - Switching to **Live AWS Mode** without valid AWS credentials displays clear STS/IAM remediation instructions without crashing the backend or exposing secrets.

---

## Resource Cleanup (Preventing AWS Charges)

If you ran `terraform apply`, remove all AWS resources immediately after your demo/interview:

```bash
# 1. Empty the S3 bucket (Terraform sets force_destroy = false by default)
aws s3 rm s3://$(terraform -chdir=terraform output -raw s3_bucket_name) --recursive

# 2. If versioning was enabled, delete remaining object versions via AWS CLI or Console, then:
cd terraform
terraform destroy
```
Verify in the AWS Console (`EC2`, `S3`, `CloudWatch`, `VPC`) that zero paid resources remain active.
