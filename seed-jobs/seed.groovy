// Seed Job DSL - Auto-creates multi-branch pipelines for all teams
// ═══════════════════════════════════════════════════════════════════════════════
// This runs after team onboarding. Reads config/teams/*.json and creates
// Jenkins folders + multi-branch pipeline jobs for each repository.
// ═══════════════════════════════════════════════════════════════════════════════

import groovy.json.JsonSlurper
import java.io.File

def configDir = new File("${WORKSPACE}/config/teams")

configDir.eachFileMatch(~/team-.*\.json/) { configFile ->
    def config = new JsonSlurper().parse(configFile)
    def teamName = config.teamName
    def displayName = config.displayName
    def folder = config.folder

    println "Processing team: ${teamName}"

    // Create team folder
    folder(folder) {
        displayName(displayName)
        description("Managed by jenkins-platform-infra. Team: ${teamName}")
        properties {
            authorizationMatrix {
                inheritanceStrategy { inheriting() }
                permissions([
                    "GROUP:Job/Build:${config.ownerGroup}",
                    "GROUP:Job/Cancel:${config.ownerGroup}",
                    "GROUP:Job/Configure:${config.ownerGroup}",
                    "GROUP:Job/Read:${config.ownerGroup}",
                    "GROUP:Job/Workspace:${config.ownerGroup}",
                    "GROUP:Run/Replay:${config.ownerGroup}",
                    "GROUP:Run/Update:${config.ownerGroup}",
                ])
            }
            folderLibraries {
                libraries {
                    libraryConfiguration {
                        name(config.sharedLibrary.name)
                        defaultVersion(config.sharedLibrary.version)
                        implicit(config.sharedLibrary.implicit)
                        retriever {
                            modernSCM {
                                scm {
                                    git {
                                        remote('https://gitlab.internal/platform/jenkins-shared-library.git')
                                        credentialsId('gitlab-api-token')
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // Create multi-branch pipeline for each repository
    config.repositories.each { repo ->
        multibranchPipelineJob("${folder}/${repo.name}") {
            displayName(repo.name)
            description("Auto-generated from jenkins-platform-infra. Type: ${repo.pipelineType}")

            branchSources {
                branchSource {
                    source {
                        git {
                            remote(repo.url)
                            credentialsId('gitlab-api-token')
                            traits {
                                gitBranchDiscovery()
                                gitTagDiscovery()
                                headWildcardFilter {
                                    includes('main release/* feature/*')
                                    excludes('')
                                }
                            }
                        }
                    }
                    strategy {
                        defaultBranchPropertyStrategy {
                            props {
                                noTriggerBranchProperty()
                            }
                        }
                    }
                }
            }

            orphanedItemStrategy {
                discardOldItems {
                    numToKeep(20)
                    daysToKeep(30)
                }
            }

            triggers {
                periodicFolderTrigger {
                    interval('5m')
                }
            }

            configure { node ->
                // Set concurrent build limit from team config
                def properties = node / 'properties'
                def throttle = properties / 'org.bnjn.jenkins.plugins.multibranch.BranchConcurrencyConfig'
                throttle << {
                    maxConcurrentPerBranch(2)
                    maxConcurrentTotal(config.resourceQuota.maxConcurrentBuilds)
                }
            }
        }
    }

    println "  Created ${config.repositories.size()} pipelines for ${teamName}"
}
