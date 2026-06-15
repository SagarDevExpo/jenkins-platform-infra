#!/usr/bin/env groovy
/**
 * deployToECS - Deploy container to AWS ECS Fargate
 * Uses blue-green deployment with CodeDeploy
 */
def call(Map config = [:]) {
    def appName  = config.appName
    def imageTag = config.imageTag
    def cluster  = config.cluster ?: "${appName}-cluster"
    def service  = config.service ?: "${appName}-service"
    def region   = config.region ?: env.AWS_REGION

    echo "Deploying ${appName}:${imageTag} to ECS cluster: ${cluster}"

    sh """
        # Update task definition with new image
        TASK_DEF=\$(aws ecs describe-task-definition \
          --task-definition ${appName} \
          --region ${region} \
          --query 'taskDefinition' \
          --output json)

        # Replace image tag in task definition
        NEW_TASK_DEF=\$(echo \$TASK_DEF | jq --arg IMG "${env.ECR_REGISTRY}/${appName}:${imageTag}" \
          '.containerDefinitions[0].image = \$IMG | del(.taskDefinitionArn, .revision, .status, .requiresAttributes, .compatibilities, .registeredAt, .registeredBy)')

        # Register new task definition
        NEW_REVISION=\$(aws ecs register-task-definition \
          --region ${region} \
          --cli-input-json "\$NEW_TASK_DEF" \
          --query 'taskDefinition.taskDefinitionArn' \
          --output text)

        echo "Registered new task definition: \$NEW_REVISION"

        # Update service with new task definition
        aws ecs update-service \
          --region ${region} \
          --cluster ${cluster} \
          --service ${service} \
          --task-definition \$NEW_REVISION \
          --force-new-deployment

        # Wait for deployment to stabilize
        echo "Waiting for service to stabilize..."
        aws ecs wait services-stable \
          --region ${region} \
          --cluster ${cluster} \
          --services ${service}

        echo "Deployment complete: ${appName}:${imageTag}"
    """
}
