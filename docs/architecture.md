# Jenkins Platform Architecture

This platform runs Jenkins on Amazon EKS using Configuration as Code, Git-driven
team onboarding, ephemeral Kubernetes agents, and a two-tier storage model:

- **EFS** for durable Jenkins controller state.
- **FSx for Lustre** for high-throughput EDA/HPC agent workspaces.

## High-Level Flow

```mermaid
flowchart TD
    Dev[Developers / Platform Team] --> GitLab[GitLab Repository<br/>jenkins-platform-infra]
    GitLab --> GitLabCI[GitLab CI<br/>validate package upload]
    GitLabCI --> CodePipeline[AWS CodePipeline]
    CodePipeline --> PreStacks[Pre-stacks<br/>IAM / KMS]
    CodePipeline --> EKSStack[EKS Cluster Stack]
    CodePipeline --> NodeGroups[Controller + Agent Node Groups]
    CodePipeline --> ALB[Internal ALB + DNS]
    CodePipeline --> EFSStack[EFS Controller Storage]
    CodePipeline --> FSxStack[FSx Lustre EDA/HPC Workspace]
    CodePipeline --> Helm[Helm + kubectl Deploy]

    Helm --> Controllers[Jenkins Controller Pods]
    Helm --> Agents[Jenkins Agent Templates]
```

## Runtime Architecture

```mermaid
flowchart TB
    subgraph AWS[AWS Account / VPC]
        subgraph EKS[Amazon EKS Cluster]
            subgraph ControllersNS[jenkins-controllers namespace]
                ControllerA[Jenkins Controller A<br/>/var/jenkins_home]
                ControllerB[Jenkins Controller B<br/>/var/jenkins_home]
            end

            subgraph AgentsNS[jenkins-agents namespace]
                DefaultAgent[Default Agent<br/>docker linux<br/>ephemeral /tmp]
                DindAgent[DinD Agent<br/>docker-build]
                CriticalAgent[Critical Agent<br/>release on-demand]
                LargeAgent[Large Agent<br/>large hpc eda<br/>/workspace]
            end

            EFSCSI[EFS CSI Driver]
            FSxCSI[FSx CSI Driver]
        end

        subgraph Storage[Storage Services]
            EFS[EFS File System<br/>Multi-AZ NFS<br/>Controller state]
            FSx[FSx for Lustre<br/>High-throughput parallel FS<br/>EDA/HPC workspace]
        end

        subgraph Network[Network Entry]
            ALB[Internal ALB<br/>HTTPS]
            Route53[Route53<br/>jenkins.corp.internal]
        end
    end

    Users[Users] --> Route53 --> ALB --> ControllerA
    ALB --> ControllerB

    ControllerA --> DefaultAgent
    ControllerA --> DindAgent
    ControllerA --> CriticalAgent
    ControllerA --> LargeAgent

    ControllerA --> EFSCSI --> EFS
    ControllerB --> EFSCSI --> EFS
    LargeAgent --> FSxCSI --> FSx
```

## Storage Architecture

```mermaid
flowchart LR
    subgraph ControllerState[Jenkins Controller State]
        Controller[Jenkins Controller Pod]
        JenkinsHome[/var/jenkins_home/]
        ControllerPVC[jenkins-controller-a-pvc]
        ControllerPV[jenkins-controller-a-pv]
        EFSAP[EFS Access Point<br/>/jenkins/controller-a]
        EFS[(Amazon EFS)]

        Controller --> JenkinsHome --> ControllerPVC --> ControllerPV --> EFSAP --> EFS
    end

    subgraph HPCWorkspace[EDA/HPC Agent Workspace]
        Agent[Large Jenkins Agent Pod]
        Workspace[/workspace/]
        FSxPVC[jenkins-eda-workspace-pvc]
        FSxPV[jenkins-eda-workspace-pv]
        FSx[(Amazon FSx for Lustre)]

        Agent --> Workspace --> FSxPVC --> FSxPV --> FSx
    end
```

## Why Two Storage Tiers?

| Workload | Storage | Mount Path | Reason |
|----------|---------|------------|--------|
| Jenkins controller state | EFS | `/var/jenkins_home` | Durable, simple, Multi-AZ, `ReadWriteMany`, easy controller recovery |
| Normal agent scratch | Pod-local ephemeral storage | `/tmp` or default workspace | Fast enough for short-lived CI jobs, disappears after job |
| EDA/HPC agent workspace | FSx for Lustre | `/workspace` | Parallel filesystem performance for large source trees, simulations, generated files, and shared build caches |

EFS is intentionally kept as the controller storage layer because Jenkins state
should be boring, durable, and easy to recover. FSx for Lustre is intentionally
limited to large EDA/HPC agents because those workloads need high aggregate
throughput and parallel file access.

## Controller vs Agent Responsibilities

```mermaid
flowchart LR
    Controller[Jenkins Controller<br/>brain / scheduler / UI]
    Agent[Jenkins Agent<br/>worker / build executor]

    Controller -->|schedules build| Agent
    Controller -->|stores config, jobs, metadata| EFS[(EFS)]
    Agent -->|runs compile, tests, simulations| FSx[(FSx for Lustre)]
    Agent -->|publishes artifacts| Artifacts[(S3 / Artifactory)]
```

The controller should not execute builds. It schedules work, stores Jenkins
metadata, and manages plugins/configuration. Agents do the heavy work and are
safe to replace after each job.

## Deployment Order

```mermaid
sequenceDiagram
    participant Script as deploy_eks_cluster.sh
    participant CFN as CloudFormation
    participant EKS as EKS
    participant K8s as Kubernetes API
    participant Helm as Helm

    Script->>CFN: Deploy IAM pre-stacks
    Script->>CFN: Deploy EKS cluster
    Script->>CFN: Deploy node groups
    Script->>CFN: Deploy ALB
    Script->>CFN: Deploy EFS
    Script->>CFN: Deploy FSx for Lustre
    Script->>EKS: update-kubeconfig
    Script->>Helm: Install ALB controller, FSx CSI, Karpenter
    Script->>K8s: Apply EFS PV/PVC manifests
    Script->>K8s: Apply FSx Lustre PV/PVC manifests
```

## Key Files

| Area | File |
|------|------|
| EKS cluster and CSI IAM roles | `stacks.d/EKSCluster.yaml` |
| EFS controller storage | `stacks.d/EFSFileSystem.yaml` |
| FSx for Lustre workspace | `stacks.d/FSxLustreFileSystem.yaml` |
| EFS Kubernetes PV/PVC | `helm/jenkins-controller/efs-storage.yaml` |
| FSx Kubernetes PV/PVC | `helm/jenkins-agents/fsx-lustre-storage.yaml` |
| Jenkins controller Helm values | `helm/jenkins-controller/values.yaml` |
| Jenkins agent templates | `casc/jenkins.yaml` |
| End-to-end deployment | `scripts/deploy_eks_cluster.sh` |

## Important Operational Notes

- FSx for Lustre is AZ-local high-performance storage in this design.
- The `large hpc eda` agent template is pinned to `us-east-1a` to stay near the FSx subnet.
- If `PrivateSubnet1` maps to a different AZ, update the large-agent node selector in `casc/jenkins.yaml`.
- EFS data is retained if a Kubernetes PVC/PV is deleted because the reclaim policy is `Retain`.
- FSx for Lustre is not a replacement for Jenkins controller home in this architecture; it is the fast workspace tier.
