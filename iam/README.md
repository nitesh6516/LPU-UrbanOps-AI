# IAM & Least-Privilege Credential Configuration

## Security Rules
1. **Never place AWS credentials in `frontend/`** (`VITE_*` variables are compiled into public browser bundles).
2. **Never commit `.env`, `~/.aws/credentials`, or `terraform.tfvars`** to GitHub.
3. Prefer **short-lived credentials** (`IAM Instance Profile` on EC2 or `AWS IAM Identity Center / SSO`) over long-lived IAM user keys.

## Option A — Production EC2 IAM Role (Recommended)
1. Provision `terraform/` which creates `aws_iam_role.urbanops_ec2` with `ec2-instance-trust-policy.json` and `urbanops-backend-least-privilege-policy.json`.
2. Attach the Instance Profile (`aws_iam_instance_profile.urbanops_ec2`) to the backend EC2 instance.
3. Keep `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` **unset** in `.env`; Boto3 reads temporary IMDSv2 credentials automatically.

## Option B — Local Developer AWS CLI / SSO Profile
```bash
aws configure --profile urbanops-dev
# Enter IAM user keys restricted with urbanops-backend-least-privilege-policy.json
```
Then set in `backend/.env` (or root `.env`):
```env
AWS_MODE=live
AWS_PROFILE=urbanops-dev
AWS_REGION=ap-south-1
AWS_S3_BUCKET=your-created-bucket-name
```

## Option C — Optional STS AssumeRole
Set `AWS_ROLE_ARN=arn:aws:iam::<ACCOUNT_ID>:role/lpu-urbanops-ai-prod-ec2-role` so the backend calls `sts:AssumeRole` for short-lived session credentials.
