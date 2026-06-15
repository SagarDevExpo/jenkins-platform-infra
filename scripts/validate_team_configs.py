#!/usr/bin/env python3
"""
Validate Team Configuration Files
═══════════════════════════════════════════════════════════════════════════════
Runs during CI to catch config errors before deployment.
"""

import json
import sys
from pathlib import Path

REQUIRED_FIELDS = [
    "teamName", "displayName", "controller", "folder",
    "ownerGroup", "repositories", "resourceQuota", "agentConfig"
]

REQUIRED_QUOTA_FIELDS = ["maxConcurrentBuilds", "cpuRequest", "cpuLimit", "memoryRequest", "memoryLimit", "maxPods"]

VALID_PIPELINE_TYPES = ["java-microservice", "java-batch", "python-etl", "cdk-deploy", "node-service", "docker-only"]
VALID_LABELS = ["docker", "dind", "large", "hpc", "critical", "release"]


def validate_team_config(config_path: Path) -> list:
    """Validate a single team config. Returns list of errors."""
    errors = []

    with open(config_path) as f:
        try:
            config = json.load(f)
        except json.JSONDecodeError as e:
            return [f"Invalid JSON: {e}"]

    # Required fields
    for field in REQUIRED_FIELDS:
        if field not in config:
            errors.append(f"Missing required field: {field}")

    # Team name format
    if "teamName" in config:
        if not config["teamName"].replace("-", "").replace("_", "").isalnum():
            errors.append(f"teamName must be alphanumeric with hyphens: {config['teamName']}")

    # Resource quota validation
    if "resourceQuota" in config:
        quota = config["resourceQuota"]
        for field in REQUIRED_QUOTA_FIELDS:
            if field not in quota:
                errors.append(f"Missing resourceQuota field: {field}")
        if quota.get("maxPods", 0) > 100:
            errors.append(f"maxPods exceeds cluster limit (100): {quota['maxPods']}")
        if quota.get("maxConcurrentBuilds", 0) > 50:
            errors.append(f"maxConcurrentBuilds too high (max 50): {quota['maxConcurrentBuilds']}")

    # Repository validation
    for repo in config.get("repositories", []):
        if "name" not in repo or "url" not in repo:
            errors.append(f"Repository missing name or url: {repo}")
        if repo.get("pipelineType") and repo["pipelineType"] not in VALID_PIPELINE_TYPES:
            errors.append(f"Invalid pipelineType '{repo['pipelineType']}' for repo {repo.get('name')}")

    # Agent config validation
    if "agentConfig" in config:
        for label in config["agentConfig"].get("allowedLabels", []):
            if label not in VALID_LABELS:
                errors.append(f"Invalid agent label: {label}")

    return errors


def main():
    config_dir = Path("config/teams/")
    all_errors = {}
    team_names = set()

    for config_file in sorted(config_dir.glob("team-*.json")):
        errors = validate_team_config(config_file)
        if errors:
            all_errors[config_file.name] = errors

        # Check for duplicate team names
        with open(config_file) as f:
            config = json.load(f)
            name = config.get("teamName", "")
            if name in team_names:
                all_errors.setdefault(config_file.name, []).append(f"Duplicate teamName: {name}")
            team_names.add(name)

    if all_errors:
        print("VALIDATION FAILED\n")
        for filename, errors in all_errors.items():
            print(f"  {filename}:")
            for error in errors:
                print(f"    - {error}")
        sys.exit(1)
    else:
        print(f"All {len(team_names)} team configs validated successfully.")
        sys.exit(0)


if __name__ == "__main__":
    main()
