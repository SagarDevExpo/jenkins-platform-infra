#!/usr/bin/env groovy
/**
 * standardPipeline - Shared Pipeline Library Entry Point
 * ═══════════════════════════════════════════════════════════════════════════════
 * Teams call this single function from their Jenkinsfile:
 *
 *   @Library('jenkins-shared-library') _
 *   standardPipeline(
 *     appName: 'payroll-api',
 *     buildTool: 'maven',
 *     deployTarget: 'ecs',
 *     ecrRepo: 'payroll-api'
 *   )
 * ═══════════════════════════════════════════════════════════════════════════════
 */
def call(Map config = [:]) {
    // Defaults
    def appName       = config.appName ?: env.JOB_BASE_NAME
    def buildTool     = config.buildTool ?: 'maven'
    def jdkVersion    = config.jdkVersion ?: 'jdk17'
    def deployTarget  = config.deployTarget ?: 'ecs'
    def ecrRepo       = config.ecrRepo ?: appName
    def runSonar      = config.runSonar != false
    def runIntTests   = config.runIntTests ?: false
    def agentLabel    = config.agentLabel ?: 'docker'
    def notifySlack   = config.notifySlack != false
    def slackChannel  = config.slackChannel ?: '#ci-notifications'

    pipeline {
        agent { label agentLabel }

        options {
            buildDiscarder(logRotator(numToKeepStr: '20'))
            timestamps()
            ansiColor('xterm')
            timeout(time: 60, unit: 'MINUTES')
            disableConcurrentBuilds(abortPrevious: true)
        }

        environment {
            AWS_REGION      = 'us-east-1'
            ECR_REGISTRY    = "${env.AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
            IMAGE_TAG       = "${env.GIT_COMMIT?.take(8) ?: 'latest'}"
            APP_NAME        = "${appName}"
        }

        stages {
            stage('Checkout') {
                steps {
                    checkout scm
                    script {
                        env.GIT_COMMIT_SHORT = sh(script: 'git rev-parse --short HEAD', returnStdout: true).trim()
                        env.GIT_BRANCH_NAME = env.BRANCH_NAME ?: sh(script: 'git rev-parse --abbrev-ref HEAD', returnStdout: true).trim()
                    }
                }
            }

            stage('Build') {
                steps {
                    script {
                        switch (buildTool) {
                            case 'maven':
                                sh "mvn clean package -DskipTests -B -q"
                                break
                            case 'gradle':
                                sh "./gradlew clean build -x test --no-daemon"
                                break
                            case 'python':
                                sh """
                                    python3 -m venv .venv
                                    . .venv/bin/activate
                                    pip install -r requirements.txt
                                """
                                break
                            case 'node':
                                sh "npm ci && npm run build"
                                break
                        }
                    }
                }
            }

            stage('Unit Test') {
                steps {
                    script {
                        switch (buildTool) {
                            case 'maven':
                                sh "mvn test -B"
                                break
                            case 'gradle':
                                sh "./gradlew test --no-daemon"
                                break
                            case 'python':
                                sh ". .venv/bin/activate && pytest tests/ --junitxml=test-results.xml --cov=src"
                                break
                            case 'node':
                                sh "npm test -- --ci --coverage"
                                break
                        }
                    }
                }
                post {
                    always {
                        junit allowEmptyResults: true, testResults: '**/test-results*.xml,**/surefire-reports/*.xml'
                    }
                }
            }

            stage('SonarQube Analysis') {
                when { expression { return runSonar } }
                steps {
                    withSonarQubeEnv('sonarqube') {
                        sh """
                            sonar-scanner \
                              -Dsonar.projectKey=${appName} \
                              -Dsonar.projectName=${appName} \
                              -Dsonar.sources=src \
                              -Dsonar.java.binaries=target/classes
                        """
                    }
                }
            }

            stage('Quality Gate') {
                when { expression { return runSonar } }
                steps {
                    timeout(time: 5, unit: 'MINUTES') {
                        waitForQualityGate abortPipeline: true
                    }
                }
            }

            stage('Docker Build & Push') {
                when {
                    anyOf {
                        branch 'main'
                        branch 'release/*'
                    }
                }
                agent { label 'dind' }
                steps {
                    sh """
                        aws ecr get-login-password --region ${AWS_REGION} | \
                          docker login --username AWS --password-stdin ${ECR_REGISTRY}

                        docker build \
                          --build-arg APP_VERSION=${IMAGE_TAG} \
                          --label git.commit=${env.GIT_COMMIT_SHORT} \
                          --label git.branch=${env.GIT_BRANCH_NAME} \
                          -t ${ECR_REGISTRY}/${ecrRepo}:${IMAGE_TAG} \
                          -t ${ECR_REGISTRY}/${ecrRepo}:latest .

                        docker push ${ECR_REGISTRY}/${ecrRepo}:${IMAGE_TAG}
                        docker push ${ECR_REGISTRY}/${ecrRepo}:latest
                    """
                }
            }

            stage('Integration Tests') {
                when { expression { return runIntTests } }
                steps {
                    sh """
                        docker-compose -f docker-compose.test.yml up -d
                        sleep 10
                        mvn verify -Pintegration-test -B
                    """
                }
                post {
                    always {
                        sh "docker-compose -f docker-compose.test.yml down -v"
                    }
                }
            }

            stage('Deploy') {
                when {
                    branch 'main'
                }
                steps {
                    script {
                        switch (deployTarget) {
                            case 'ecs':
                                deployToECS(appName: appName, imageTag: IMAGE_TAG)
                                break
                            case 'eks':
                                deployToEKS(appName: appName, imageTag: IMAGE_TAG)
                                break
                            case 'lambda':
                                deployLambda(appName: appName)
                                break
                        }
                    }
                }
            }
        }

        post {
            success {
                script {
                    if (notifySlack) {
                        slackSend(
                            channel: slackChannel,
                            color: 'good',
                            message: "✓ *${appName}* build #${env.BUILD_NUMBER} succeeded\n${env.GIT_BRANCH_NAME} @ ${env.GIT_COMMIT_SHORT}"
                        )
                    }
                }
            }
            failure {
                script {
                    if (notifySlack) {
                        slackSend(
                            channel: slackChannel,
                            color: 'danger',
                            message: "✗ *${appName}* build #${env.BUILD_NUMBER} FAILED\n${env.GIT_BRANCH_NAME} @ ${env.GIT_COMMIT_SHORT}\n<${env.BUILD_URL}|View Build>"
                        )
                    }
                }
            }
            cleanup {
                cleanWs()
            }
        }
    }
}
