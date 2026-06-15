#!/usr/bin/env groovy
/**
 * deployToEKS - Deploy container to EKS via Helm
 */
def call(Map config = [:]) {
    def appName   = config.appName
    def imageTag  = config.imageTag
    def namespace = config.namespace ?: appName
    def chartPath = config.chartPath ?: "helm/${appName}"
    def region    = config.region ?: env.AWS_REGION
    def cluster   = config.eksCluster ?: 'app-cluster'

    echo "Deploying ${appName}:${imageTag} to EKS namespace: ${namespace}"

    sh """
        aws eks update-kubeconfig --name ${cluster} --region ${region}

        helm upgrade --install ${appName} ${chartPath} \
          --namespace ${namespace} \
          --create-namespace \
          --set image.repository=${env.ECR_REGISTRY}/${appName} \
          --set image.tag=${imageTag} \
          --set deployment.annotations.git-commit=${env.GIT_COMMIT_SHORT} \
          --wait --timeout 5m

        # Verify rollout
        kubectl rollout status deployment/${appName} -n ${namespace} --timeout=300s
    """
}
