#!/bin/bash
# ═══════════════════════════════════════════════════════════════════════════════
# Set Environment Variables
# ═══════════════════════════════════════════════════════════════════════════════
# Loads environment context for scripts. Same pattern as commercehub-infra.

# Load persistent environment if exists
if [ -e .persistent_environment ]; then
    export $(cat .persistent_environment | xargs)
fi

# Stack naming
export STACKNAME="${STACKNAME:-jenkins-platform}"
export EKS_CLUSTER_NAME="${EKS_CLUSTER_NAME:-jenkins-cicd-cluster}"
export AWS_REGION="${AWS_REGION:-us-east-1}"

# Get AWS Account ID
export AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query 'Account' --output text 2>/dev/null || echo "unknown")

# Artifact bucket (stored in SSM)
export ARTIFACT_BUCKET=$(aws ssm get-parameter \
    --name '/devOps/tooling/artifact-bucket/name' \
    --query 'Parameter.Value' \
    --output text 2>/dev/null || echo "jenkins-platform-artifacts")

export ARTIFACT_PATH="${STACKNAME}/${STACKNAME}"

echo "Environment loaded:"
echo "  STACKNAME:        ${STACKNAME}"
echo "  EKS_CLUSTER_NAME: ${EKS_CLUSTER_NAME}"
echo "  AWS_REGION:       ${AWS_REGION}"
echo "  AWS_ACCOUNT_ID:   ${AWS_ACCOUNT_ID}"
echo "  ARTIFACT_BUCKET:  ${ARTIFACT_BUCKET}"
