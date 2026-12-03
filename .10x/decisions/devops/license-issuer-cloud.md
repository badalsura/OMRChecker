# DevOps — license-issuer-cloud
- Deploy: `npx wrangler deploy` from tools/license_cloud (KV auto-provisioned, wrangler 4.45+). Secrets via `wrangler secret put`. CI runs node tests in test.yml; no auto-deploy (Badal deploys by hand). Rollback: `npx wrangler rollback`.
