#!/usr/bin/env python3
"""
Preprocess Templates
═══════════════════════════════════════════════════════════════════════════════
Resolves variables in CloudFormation templates.
Same pattern as commercehub-infra preprocessTemplates.py.
Generates .yamlc/.jsonc compiled templates from source.
"""

import json
import os
import re
import sys
from glob import glob
from pathlib import Path


def load_defaults():
    """Load default variables from config/."""
    defaults = {}
    defaults_file = Path("config/defaults.json")
    if defaults_file.exists():
        with open(defaults_file) as f:
            defaults = json.load(f)
    return defaults


def resolve_variables(content: str, variables: dict) -> str:
    """Replace {{variable}} placeholders with values."""
    def replacer(match):
        key = match.group(1)
        if key in variables:
            return str(variables[key])
        # Leave SSM resolve directives intact
        if key.startswith("resolve:"):
            return "{{" + key + "}}"
        print(f"  WARNING: Unresolved variable: {key}", file=sys.stderr)
        return match.group(0)

    return re.sub(r'\{\{(\S+?)\}\}', replacer, content)


def preprocess_file(filepath: str, variables: dict) -> str:
    """Read and preprocess a single template file."""
    with open(filepath) as f:
        content = f.read()
    return resolve_variables(content, variables)


def main():
    variables = load_defaults()

    # Add environment variables as available substitutions
    variables.update({
        "AWS_ACCOUNT_ID": os.environ.get("AWS_ACCOUNT_ID", "UNKNOWN"),
        "AWS_REGION": os.environ.get("AWS_REGION", "us-east-1"),
        "STACKNAME": os.environ.get("STACKNAME", "jenkins-platform"),
        "EKS_CLUSTER_NAME": os.environ.get("EKS_CLUSTER_NAME", "jenkins-cicd-cluster"),
    })

    # Process all YAML/JSON templates in stacks.d/ and prestacks.d/
    template_dirs = ["stacks.d", "prestacks.d"]
    processed = 0

    for template_dir in template_dirs:
        for pattern in ["*.yaml", "*.json"]:
            for filepath in glob(f"{template_dir}/{pattern}"):
                output_path = filepath + "c"  # .yamlc / .jsonc
                content = preprocess_file(filepath, variables)
                with open(output_path, 'w') as f:
                    f.write(content)
                processed += 1

    print(f"Preprocessed {processed} templates", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
