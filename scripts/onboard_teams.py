#!/usr/bin/env python3
"""
Team Onboarding Script
═══════════════════════════════════════════════════════════════════════════════
Reads team config JSON files and provisions:
  1. Kubernetes namespace + ResourceQuota
  2. Jenkins CasC team overlay (RBAC, credentials, folders)
  3. Seed job to create multi-branch pipelines
  4. Slack notification setup

Usage:
  python3 onboard_teams.py --config-dir config/teams/
  python3 onboard_teams.py --team payroll  (single team)
"""

import argparse
import json
import os
import sys
import subprocess
from pathlib import Path
from typing import Dict, List

import boto3
from kubernetes import client, config


def load_team_configs(config_dir: str, team_filter: str = None) -> List[Dict]:
    """Load all team config JSONs from directory."""
    configs = []
    for config_file in Path(config_dir).glob("team-*.json"):
        with open(config_file) as f:
            team_config = json.load(f)
            if team_filter and team_config["teamName"] != team_filter:
                continue
            configs.append(team_config)
    return configs


def create_namespace(team_config: Dict, k8s_core: client.CoreV1Api):
    """Create team namespace with labels."""
    namespace = f"jenkins-agents-{team_config['teamName']}"
    ns_body = client.V1Namespace(
        metadata=client.V1ObjectMeta(
            name=namespace,
            labels={
                "platform": "jenkins-cicd",
                "team": team_config["teamName"],
                "managed-by": "jenkins-platform-infra",
            },
        )
    )
    try:
        k8s_core.create_namespace(body=ns_body)
        print(f"  Created namespace: {namespace}")
    except client.exceptions.ApiException as e:
        if e.status == 409:
            print(f"  Namespace {namespace} already exists, updating...")
            k8s_core.patch_namespace(name=namespace, body=ns_body)
        else:
            raise


def apply_resource_quota(team_config: Dict, k8s_core: client.CoreV1Api):
    """Apply resource quota to team namespace."""
    namespace = f"jenkins-agents-{team_config['teamName']}"
    quota = team_config["resourceQuota"]

    quota_body = client.V1ResourceQuota(
        metadata=client.V1ObjectMeta(
            name=f"{team_config['teamName']}-quota",
            namespace=namespace,
        ),
        spec=client.V1ResourceQuotaSpec(
            hard={
                "requests.cpu": quota["cpuRequest"],
                "limits.cpu": quota["cpuLimit"],
                "requests.memory": quota["memoryRequest"],
                "limits.memory": quota["memoryLimit"],
                "pods": str(quota["maxPods"]),
            }
        ),
    )
    try:
        k8s_core.create_namespaced_resource_quota(namespace=namespace, body=quota_body)
        print(f"  Applied ResourceQuota: cpu={quota['cpuRequest']}, mem={quota['memoryRequest']}, pods={quota['maxPods']}")
    except client.exceptions.ApiException as e:
        if e.status == 409:
            k8s_core.replace_namespaced_resource_quota(
                name=f"{team_config['teamName']}-quota",
                namespace=namespace,
                body=quota_body,
            )
            print(f"  Updated ResourceQuota for {team_config['teamName']}")
        else:
            raise


def create_network_policy(team_config: Dict, k8s_net: client.NetworkingV1Api):
    """Create NetworkPolicy for team isolation."""
    namespace = f"jenkins-agents-{team_config['teamName']}"

    # Allow traffic only from Jenkins controller and within team namespace
    policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": f"{team_config['teamName']}-isolation",
            "namespace": namespace,
        },
        "spec": {
            "podSelector": {},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [
                {
                    "from": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {"app": "jenkins-controller"}
                            }
                        },
                        {"podSelector": {}},  # Within same namespace
                    ]
                }
            ],
            "egress": [
                {"to": [{"ipBlock": {"cidr": "0.0.0.0/0"}}]}  # Allow outbound (for builds)
            ],
        },
    }
    try:
        k8s_net.create_namespaced_network_policy(
            namespace=namespace,
            body=policy,
        )
        print(f"  Applied NetworkPolicy: {team_config['teamName']}-isolation")
    except client.exceptions.ApiException as e:
        if e.status == 409:
            print(f"  NetworkPolicy already exists for {team_config['teamName']}")
        else:
            raise


def sync_credentials_from_ssm(team_config: Dict, k8s_core: client.CoreV1Api):
    """Pull credentials from AWS SSM and create K8s secrets."""
    ssm = boto3.client("ssm", region_name=os.environ.get("AWS_REGION", "us-east-1"))
    namespace = "jenkins-controllers"  # Secrets needed by controller

    secret_data = {}
    for cred in team_config.get("credentials", []):
        try:
            response = ssm.get_parameter(Name=cred["ssmPath"], WithDecryption=True)
            secret_data[cred["id"]] = response["Parameter"]["Value"]
        except ssm.exceptions.ParameterNotFound:
            print(f"  WARNING: SSM parameter not found: {cred['ssmPath']}")
            continue

    if secret_data:
        import base64

        secret_body = client.V1Secret(
            metadata=client.V1ObjectMeta(
                name=f"jenkins-team-{team_config['teamName']}-secrets",
                namespace=namespace,
                labels={
                    "team": team_config["teamName"],
                    "jenkins.io/credentials-type": "secretText",
                },
            ),
            type="Opaque",
            data={k: base64.b64encode(v.encode()).decode() for k, v in secret_data.items()},
        )
        try:
            k8s_core.create_namespaced_secret(namespace=namespace, body=secret_body)
            print(f"  Created secrets for team: {team_config['teamName']}")
        except client.exceptions.ApiException as e:
            if e.status == 409:
                k8s_core.replace_namespaced_secret(
                    name=f"jenkins-team-{team_config['teamName']}-secrets",
                    namespace=namespace,
                    body=secret_body,
                )
                print(f"  Updated secrets for team: {team_config['teamName']}")
            else:
                raise


def generate_casc_overlay(team_config: Dict) -> str:
    """Generate JCasC YAML overlay for the team."""
    casc = {
        "jenkins": {
            "authorizationStrategy": {
                "roleBased": {
                    "roles": {
                        "items": [
                            {
                                "name": f"team-{team_config['teamName']}-developer",
                                "description": f"{team_config['displayName']} team developers",
                                "permissions": [
                                    "Job/Build",
                                    "Job/Cancel",
                                    "Job/Configure",
                                    "Job/Read",
                                    "Job/Workspace",
                                    "Run/Replay",
                                ],
                                "pattern": f"^{team_config['folder']}/.*",
                                "entries": [{"group": team_config["ownerGroup"]}],
                            }
                        ]
                    }
                }
            }
        }
    }
    import yaml
    return yaml.dump(casc, default_flow_style=False)


def apply_casc_configmap(team_config: Dict, k8s_core: client.CoreV1Api):
    """Create/update ConfigMap with team CasC overlay."""
    namespace = "jenkins-controllers"
    casc_yaml = generate_casc_overlay(team_config)

    cm_body = client.V1ConfigMap(
        metadata=client.V1ObjectMeta(
            name=f"jenkins-casc-team-{team_config['teamName']}",
            namespace=namespace,
            labels={
                "app": "jenkins",
                "team": team_config["teamName"],
                "jenkins-casc": "true",  # Sidecar watches this label
            },
        ),
        data={f"team-{team_config['teamName']}.yaml": casc_yaml},
    )
    try:
        k8s_core.create_namespaced_config_map(namespace=namespace, body=cm_body)
        print(f"  Created CasC ConfigMap for team: {team_config['teamName']}")
    except client.exceptions.ApiException as e:
        if e.status == 409:
            k8s_core.replace_namespaced_config_map(
                name=f"jenkins-casc-team-{team_config['teamName']}",
                namespace=namespace,
                body=cm_body,
            )
            print(f"  Updated CasC ConfigMap for team: {team_config['teamName']}")
        else:
            raise


def main():
    parser = argparse.ArgumentParser(description="Onboard teams to Jenkins platform")
    parser.add_argument("--config-dir", default="config/teams/", help="Directory with team configs")
    parser.add_argument("--team", help="Onboard specific team only")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without executing")
    args = parser.parse_args()

    # Load kubeconfig (in-cluster or local)
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()

    k8s_core = client.CoreV1Api()
    k8s_net = client.NetworkingV1Api()

    team_configs = load_team_configs(args.config_dir, args.team)

    if not team_configs:
        print("ERROR: No team configs found")
        sys.exit(1)

    print(f"Onboarding {len(team_configs)} team(s)...\n")

    for tc in team_configs:
        print(f"{'='*60}")
        print(f"Team: {tc['displayName']} ({tc['teamName']})")
        print(f"{'='*60}")

        if args.dry_run:
            print(f"  [DRY RUN] Would create namespace: jenkins-agents-{tc['teamName']}")
            print(f"  [DRY RUN] Would apply quota: {tc['resourceQuota']}")
            print(f"  [DRY RUN] Would create {len(tc.get('credentials', []))} credentials")
            print(f"  [DRY RUN] Would generate CasC overlay")
            continue

        create_namespace(tc, k8s_core)
        apply_resource_quota(tc, k8s_core)
        create_network_policy(tc, k8s_net)
        sync_credentials_from_ssm(tc, k8s_core)
        apply_casc_configmap(tc, k8s_core)
        print(f"  ✓ Team {tc['teamName']} onboarded successfully\n")

    print("\nOnboarding complete. CasC sidecar will auto-reload configuration.")


if __name__ == "__main__":
    main()
