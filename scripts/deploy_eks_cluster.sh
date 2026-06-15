#!/bin/bash
# ═══════════════════════════════════════════════════════════════════════════════
# Deploy EKS Cluster and Node Groups
# ═══════════════════════════════════════════════════════════════════════════════
# Called by GitLab CI or manually for infrastructure changes.
# Follows the commercehub-infra pattern: package → S3 → CloudFormation
# ═══════════════════════════════════════════════════════════════════════════════

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/setenvironment.sh"

AWS_REGION="${AWS_REGION:-us-east-1}"
STACK_PREFIX="jenkins-platform"

echo "=============================="
echo "Jenkins Platform EKS Deployment"
echo "Region: ${AWS_REGION}"
echo "Stack Prefix: ${STACK_PREFIX}"
echo "=============================="

# ─── HELPER FUNCTIONS ────────────────────────────────────────────────────────
deploy_stack() {
    local STACK_NAME=$1
    local TEMPLATE_FILE=$2
    local PARAMS=${3:-""}

    echo ""
    echo "--- Deploying stack: ${STACK_NAME} ---"

    if ! aws cloudformation describe-stacks --stack-name "${STACK_NAME}" --region "${AWS_REGION}" > /dev/null 2>&1; then
        echo "Creating new stack: ${STACK_NAME}"
        aws cloudformation create-stack \
            --stack-name "${STACK_NAME}" \
            --template-body "file://${TEMPLATE_FILE}" \
            --capabilities CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND \
            --parameters ${PARAMS} \
            --region "${AWS_REGION}" \
            --tags Key=Platform,Value=jenkins-cicd Key=ManagedBy,Value=jenkins-platform-infra

        echo "Waiting for stack creation..."
        aws cloudformation wait stack-create-complete \
            --stack-name "${STACK_NAME}" \
            --region "${AWS_REGION}"
    else
        echo "Updating existing stack: ${STACK_NAME}"
        if aws cloudformation update-stack \
            --stack-name "${STACK_NAME}" \
            --template-body "file://${TEMPLATE_FILE}" \
            --capabilities CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND \
            --parameters ${PARAMS} \
            --region "${AWS_REGION}" 2>&1 | grep -q "No updates"; then
            echo "No changes to apply for ${STACK_NAME}"
            return 0
        fi

        echo "Waiting for stack update..."
        aws cloudformation wait stack-update-complete \
            --stack-name "${STACK_NAME}" \
            --region "${AWS_REGION}"
    fi

    echo "✓ Stack ${STACK_NAME} deployed successfully"
}

# ─── DEPLOY PRE-STACKS (IAM, KMS, etc.) ─────────────────────────────────────
echo ""
echo "=== Phase 1: Pre-Stacks ==="
deploy_stack "${STACK_PREFIX}-iam-roles" "prestacks.d/IAMRoles.yaml" \
    "ParameterKey=ClusterName,ParameterValue=${EKS_CLUSTER_NAME}"

# ─── DEPLOY EKS CLUSTER ─────────────────────────────────────────────────────
echo ""
echo "=== Phase 2: EKS Cluster ==="
deploy_stack "${STACK_PREFIX}-eks-cluster" "stacks.d/EKSCluster.yaml" \
    "ParameterKey=Environment,ParameterValue=prod ParameterKey=ClusterName,ParameterValue=${EKS_CLUSTER_NAME}"

# ─── DEPLOY NODE GROUPS ──────────────────────────────────────────────────────
echo ""
echo "=== Phase 3: Node Groups ==="
deploy_stack "${STACK_PREFIX}-nodegroup-controllers" "stacks.d/NodeGroupControllers.yaml" \
    "ParameterKey=ClusterName,ParameterValue=${EKS_CLUSTER_NAME}"

deploy_stack "${STACK_PREFIX}-nodegroup-agents-spot" "stacks.d/NodeGroupAgentsSpot.yaml" \
    "ParameterKey=ClusterName,ParameterValue=${EKS_CLUSTER_NAME}"

# ─── DEPLOY ALB ──────────────────────────────────────────────────────────────
echo ""
echo "=== Phase 4: ALB + DNS ==="
deploy_stack "${STACK_PREFIX}-alb" "stacks.d/JenkinsALB.yaml" \
    "ParameterKey=Environment,ParameterValue=prod"

# ─── DEPLOY EFS FILE SYSTEM ─────────────────────────────────────────────────
echo ""
echo "=== Phase 5: EFS File System ==="
CLUSTER_SG=$(aws cloudformation describe-stacks \
    --stack-name "${STACK_PREFIX}-eks-cluster" \
    --query 'Stacks[0].Outputs[?OutputKey==`ClusterSecurityGroupId`].OutputValue' \
    --output text --region "${AWS_REGION}")

deploy_stack "${STACK_PREFIX}-efs" "stacks.d/EFSFileSystem.yaml" \
    "ParameterKey=Environment,ParameterValue=prod ParameterKey=ClusterSecurityGroupId,ParameterValue=${CLUSTER_SG}"

# ─── DEPLOY FSX FOR LUSTRE WORKSPACE ────────────────────────────────────────
echo ""
echo "=== Phase 6: FSx for Lustre EDA/HPC Workspace ==="
deploy_stack "${STACK_PREFIX}-fsx-lustre" "stacks.d/FSxLustreFileSystem.yaml" \
    "ParameterKey=Environment,ParameterValue=prod ParameterKey=ClusterSecurityGroupId,ParameterValue=${CLUSTER_SG}"

# ─── UPDATE KUBECONFIG ───────────────────────────────────────────────────────
echo ""
echo "=== Phase 7: Configure kubectl ==="
aws eks update-kubeconfig \
    --name "${EKS_CLUSTER_NAME}" \
    --region "${AWS_REGION}" \
    --alias "jenkins-platform"

# ─── INSTALL CLUSTER ADDONS (Karpenter, ALB Controller, etc.) ────────────────
echo ""
echo "=== Phase 8: Cluster Addons ==="

# AWS Load Balancer Controller
helm repo add eks https://aws.github.io/eks-charts
helm repo update
helm upgrade --install aws-load-balancer-controller eks/aws-load-balancer-controller \
    --namespace kube-system \
    --set clusterName="${EKS_CLUSTER_NAME}" \
    --set serviceAccount.create=true \
    --set serviceAccount.name=aws-load-balancer-controller

# FSx CSI Driver (for FSx for Lustre EDA/HPC workspace mounts)
FSX_CSI_ROLE_ARN=$(aws cloudformation describe-stacks \
    --stack-name "${STACK_PREFIX}-eks-cluster" \
    --query 'Stacks[0].Outputs[?OutputKey==`FSxCSIDriverRoleArn`].OutputValue' \
    --output text --region "${AWS_REGION}")

helm repo add aws-fsx-csi-driver https://kubernetes-sigs.github.io/aws-fsx-csi-driver
helm repo update aws-fsx-csi-driver
helm upgrade --install aws-fsx-csi-driver aws-fsx-csi-driver/aws-fsx-csi-driver \
    --namespace kube-system \
    --set controller.serviceAccount.create=true \
    --set controller.serviceAccount.name=fsx-csi-controller-sa \
    --set controller.serviceAccount.annotations."eks\\.amazonaws\\.com/role-arn"="${FSX_CSI_ROLE_ARN}"

# Karpenter (for agent autoscaling)
helm repo add karpenter https://charts.karpenter.sh
helm repo update karpenter
helm upgrade --install karpenter karpenter/karpenter \
    --namespace karpenter --create-namespace \
    --set settings.aws.clusterName="${EKS_CLUSTER_NAME}" \
    --set settings.aws.clusterEndpoint="$(aws eks describe-cluster --name ${EKS_CLUSTER_NAME} --query 'cluster.endpoint' --output text)" \
    --wait

# ─── DEPLOY EFS STORAGE MANIFESTS ───────────────────────────────────────────
echo ""
echo "=== Phase 9: EFS Controller Storage (PV + PVC) ==="

# Get EFS IDs from SSM (set by CloudFormation)
EFS_FS_ID=$(aws ssm get-parameter --name '/platform/jenkins/efs-filesystem-id' --query 'Parameter.Value' --output text)
EFS_AP_A=$(aws ssm get-parameter --name '/platform/jenkins/efs-access-point-controller-a' --query 'Parameter.Value' --output text)
EFS_AP_B=$(aws ssm get-parameter --name '/platform/jenkins/efs-access-point-controller-b' --query 'Parameter.Value' --output text)
EFS_AP_SHARED_CACHE=$(aws ssm get-parameter --name '/platform/jenkins/efs-access-point-shared-cache' --query 'Parameter.Value' --output text)

echo "  EFS Filesystem ID: ${EFS_FS_ID}"
echo "  Access Point A:    ${EFS_AP_A}"
echo "  Access Point B:    ${EFS_AP_B}"

# Create namespace first
kubectl create namespace jenkins-controllers --dry-run=client -o yaml | kubectl apply -f -

# Substitute variables and apply EFS storage manifests
sed -e "s/\${EFS_FILESYSTEM_ID}/${EFS_FS_ID}/g" \
    -e "s/\${EFS_AP_CONTROLLER_A}/${EFS_AP_A}/g" \
    -e "s/\${EFS_AP_CONTROLLER_B}/${EFS_AP_B}/g" \
    -e "s/\${EFS_AP_SHARED_CACHE}/${EFS_AP_SHARED_CACHE}/g" \
    helm/jenkins-controller/efs-storage.yaml | kubectl apply -f -

# Verify PVCs are bound
echo "  Waiting for PVCs to bind..."
kubectl wait --for=condition=Bound pvc/jenkins-controller-a-pvc -n jenkins-controllers --timeout=60s
echo "  ✓ EFS PVCs bound successfully"

# ─── DEPLOY FSX LUSTRE STORAGE MANIFESTS ────────────────────────────────────
echo ""
echo "=== Phase 10: FSx Lustre Agent Workspace (PV + PVC) ==="

FSX_LUSTRE_FS_ID=$(aws ssm get-parameter --name '/platform/jenkins/fsx-lustre-filesystem-id' --query 'Parameter.Value' --output text)
FSX_LUSTRE_DNS_NAME=$(aws ssm get-parameter --name '/platform/jenkins/fsx-lustre-dns-name' --query 'Parameter.Value' --output text)
FSX_LUSTRE_MOUNT_NAME=$(aws ssm get-parameter --name '/platform/jenkins/fsx-lustre-mount-name' --query 'Parameter.Value' --output text)

echo "  FSx Lustre Filesystem ID: ${FSX_LUSTRE_FS_ID}"
echo "  FSx Lustre DNS Name:      ${FSX_LUSTRE_DNS_NAME}"
echo "  FSx Lustre Mount Name:    ${FSX_LUSTRE_MOUNT_NAME}"

kubectl create namespace jenkins-agents --dry-run=client -o yaml | kubectl apply -f -

sed -e "s/\${FSX_LUSTRE_FILESYSTEM_ID}/${FSX_LUSTRE_FS_ID}/g" \
    -e "s/\${FSX_LUSTRE_DNS_NAME}/${FSX_LUSTRE_DNS_NAME}/g" \
    -e "s/\${FSX_LUSTRE_MOUNT_NAME}/${FSX_LUSTRE_MOUNT_NAME}/g" \
    helm/jenkins-agents/fsx-lustre-storage.yaml | kubectl apply -f -

echo "  Waiting for FSx Lustre workspace PVC to bind..."
kubectl wait --for=condition=Bound pvc/jenkins-eda-workspace-pvc -n jenkins-agents --timeout=120s
echo "  ✓ FSx Lustre workspace PVC bound successfully"

echo ""
echo "=============================="
echo "✓ EKS Infrastructure Deployed"
echo "  Cluster: ${EKS_CLUSTER_NAME}"
echo "  Region:  ${AWS_REGION}"
echo "  EFS:     ${EFS_FS_ID}"
echo "  FSx:     ${FSX_LUSTRE_FS_ID}"
echo "=============================="
