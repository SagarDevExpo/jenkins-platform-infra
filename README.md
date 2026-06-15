# Jenkins Platform Infrastructure
# ═══════════════════════════════════════════════════════════════════════════════
# CI/CD Platform as a Product - Jenkins on EKS with CasC
# ═══════════════════════════════════════════════════════════════════════════════

## Architecture

This repository defines a Jenkins platform on Amazon EKS with Git-driven
configuration, ephemeral Kubernetes agents, and a two-tier storage model:

- **EFS** backs Jenkins controller state at `/var/jenkins_home`.
- **FSx for Lustre** backs EDA/HPC agent workspaces at `/workspace`.
- **Karpenter** scales agent capacity, with Spot for normal builds and
  On-Demand fallback for critical release work.

```mermaid
flowchart TB
    GitLab[GitLab source of truth] --> CI[GitLab CI]
    CI --> Pipeline[AWS CodePipeline]
    Pipeline --> EKSCluster

    subgraph EKSCluster[Amazon EKS Cluster]
        Controller[Jenkins Controller<br/>/var/jenkins_home]
        DefaultAgent[Default/DinD/Critical Agents<br/>ephemeral workspaces]
        LargeAgent[Large EDA/HPC Agent<br/>/workspace]
    end

    Controller --> EFS[(Amazon EFS<br/>durable controller state)]
    LargeAgent --> FSx[(Amazon FSx for Lustre<br/>high-throughput workspace)]
    Controller --> DefaultAgent
    Controller --> LargeAgent
```

See `docs/architecture.md` for the full architecture documentation and Mermaid
diagrams.

## Directory Structure

```
jenkins-platform-infra/
├── .gitlab-ci.yml              # GitLab CI: validate → package → trigger CodePipeline
├── buildspec.yml               # CodeBuild: lint + upload to S3
│
├── casc/                       # Jenkins Configuration as Code
│   ├── jenkins.yaml            # Main config: security, clouds, agents, tools
│   ├── teams.yaml              # Team RBAC + folder structure
│   └── plugins.txt             # Pinned plugin versions
│
├── config/
│   └── teams/                  # Per-team onboarding configs (self-service via MR)
│       ├── team-payroll.json
│       └── team-data-engineering.json
│
├── stacks.d/                   # CloudFormation stacks
│   ├── EKSCluster.yaml         # EKS: private endpoint, OIDC, encryption
│   ├── NodeGroupControllers.yaml  # On-Demand nodes for controllers
│   ├── NodeGroupAgentsSpot.yaml   # Spot + On-Demand fallback for agents
│   ├── JenkinsALB.yaml         # Internal ALB with HTTPS + Route53
│   ├── EFSFileSystem.yaml      # Controller JENKINS_HOME persistence
│   ├── FSxLustreFileSystem.yaml # EDA/HPC high-throughput agent workspace
│   └── InfraCodePipeline.yaml  # The CodePipeline that deploys all of this
│
├── prestacks.d/                # Pre-requisite stacks (IAM, KMS)
│   └── IAMRoles.yaml           # IRSA roles, CodePipeline/Build roles
│
├── helm/
│   ├── jenkins-controller/     # Helm chart for Jenkins controller
│   │   ├── Chart.yaml
│   │   └── values.yaml         # Full production values
│   └── jenkins-agents/         # Karpenter provisioners for autoscaling
│       ├── values.yaml         # Spot strategy, instance diversification
│       └── fsx-lustre-storage.yaml # FSx PV/PVC for EDA/HPC workspaces
│
├── shared-libraries/
│   └── vars/
│       ├── standardPipeline.groovy   # Teams' single entry point
│       ├── deployToECS.groovy        # ECS deploy helper
│       └── deployToEKS.groovy        # EKS/Helm deploy helper
│
├── seed-jobs/
│   └── seed.groovy             # Job DSL: auto-creates pipelines from team config
│
├── scripts/
│   ├── setenvironment.sh       # Load env vars (same as commercehub-infra)
│   ├── deploy_eks_cluster.sh   # Full infra deployment script
│   ├── onboard_teams.py        # K8s namespace + quota + CasC overlay
│   └── validate_team_configs.py # CI validation for team JSONs
│
├── observability/
│   ├── alerts/
│   │   └── jenkins-platform-alerts.yaml  # Prometheus alerting rules
│   └── dashboards/
│       └── jenkins-platform-health.json  # Grafana dashboard
│
└── docs/
    └── architecture.md          # Current platform architecture + Mermaid diagrams
```

## Team Onboarding (Self-Service)

1. Team creates a merge request adding `config/teams/team-<name>.json`
2. GitLab CI validates the config (schema, quota limits, labels)
3. Platform team reviews and approves the MR
4. On merge:
   - CodePipeline deploys any infra changes
   - `onboard_teams.py` creates K8s namespace + ResourceQuota + NetworkPolicy
   - CasC ConfigMap is created/updated (sidecar auto-reloads Jenkins)
   - Seed job creates team folder + multi-branch pipelines
5. Team is live in ~15 minutes

## Key Design Decisions

| Decision | Rationale |
|----------|-----------|
| Multi-controller (not one big Jenkins) | Blast radius isolation, independent scaling |
| Karpenter over Cluster Autoscaler | Faster scaling, instance diversification, consolidation |
| Spot for agents, On-Demand for controllers | 70% cost savings on ephemeral workloads |
| EFS for controller home | Simple Multi-AZ ReadWriteMany storage for durable Jenkins state |
| FSx for Lustre for EDA/HPC workspaces | High-throughput parallel filesystem mounted at `/workspace` on large agents |
| JCasC with sidecar auto-reload | Hot config updates without controller restart |
| IRSA (not static AWS keys) | Security best practice, auto-rotating credentials |
| NetworkPolicy per team | Multi-tenancy isolation at network level |
| Seed jobs from Git config | Reproducible, auditable pipeline creation |

## Storage Architecture

Jenkins uses separate storage tiers for separate jobs:

| Component | Storage | Mount | Purpose |
|-----------|---------|-------|---------|
| Jenkins controller | EFS | `/var/jenkins_home` | Durable Jenkins state, jobs, plugins, metadata, recovery |
| Default/DinD/Critical agents | Ephemeral pod storage | job workspace / `/tmp` | Short-lived CI work that can be recreated |
| Large EDA/HPC agents | FSx for Lustre | `/workspace` | High-throughput source trees, simulations, compiler output, caches |

The detailed flow is documented in `docs/architecture.md`.

## Disaster Recovery

- **Controller dies**: Helm re-deploys from CasC YAML (no state loss)
- **Node terminated (Spot)**: Karpenter provisions replacement in <2min, job re-queues
- **Full cluster loss**: CloudFormation recreates EKS, Helm redeploys Jenkins
- **Config drift**: CasC sidecar detects and corrects within 60s
- **Backup**: Daily CronJob backs up JENKINS_HOME to S3

## SLOs

| Metric | Target | Alert Threshold |
|--------|--------|-----------------|
| Build queue wait time | <5 minutes | >20 jobs queued for 5min |
| P95 build duration | <10 minutes | >10min for 15min |
| Platform availability | 99.9% | Controller down >1min |
| Agent utilization | <85% | >90% for 10min |
| Spot interruption recovery | <2 minutes | >5 interruptions/hr |
