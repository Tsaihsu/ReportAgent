#!/usr/bin/env python3
"""
ReportAgent Experiment Runner — Entry Point

Usage:
    # Run ReportAgent-Large on a single project
    python main.py --project P1_social_app --variant reportagent_large

    # Run with specific model/provider
    python main.py --project P1_social_app --provider deepseek --model deepseek-chat

    # Run on all projects
    python main.py --all --variant reportagent_large

    # Run with custom config
    python main.py --project P1_social_app --config config/experiment.yaml
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

# Add project root to path
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from experiment.src.orchestrator import Orchestrator
from experiment.src.llm.client import LLMClient


def load_config(config_path: Path) -> dict:
    """Load configuration from JSON or YAML file."""
    with open(config_path, "r", encoding="utf-8") as f:
        content = f.read()
    # Try JSON first, fall back to YAML
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        pass
    try:
        import yaml
        return yaml.safe_load(content)
    except ImportError:
        raise ImportError(
            "Config file is not valid JSON and 'pyyaml' is not installed. "
            "Use JSON format for config or install pyyaml."
        )


def setup_run_directory(output_base: Path, experiment_name: str, project_name: str) -> Path:
    """Create a timestamped run directory with proper structure."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = output_base / experiment_name / project_name / timestamp
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def main():
    parser = argparse.ArgumentParser(
        description="ReportAgent Experiment Runner",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py --project P1_social_app
  python main.py --project P1_social_app --provider openai --model gpt-4o
  python main.py --all --variant reportagent_large
  python main.py --project P1_social_app --provider deepseek --model deepseek-chat
        """
    )

    # Project selection
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--project", "-p", type=str,
                       help="Project name (e.g., P1_social_app)")
    group.add_argument("--all", "-a", action="store_true",
                       help="Run on all projects in dataset")

    # Model configuration
    parser.add_argument("--provider", type=str, default="deepseek",
                        choices=["deepseek", "openai", "anthropic"],
                        help="LLM provider (default: deepseek)")
    parser.add_argument("--model", type=str, default=None,
                        help="Model name (default: provider default)")
    parser.add_argument("--api-key", type=str, default=None,
                        help="API key (default: from environment variable)")
    parser.add_argument("--api-base", type=str, default=None,
                        help="Custom API base URL (default: from env or provider default)")
    parser.add_argument("--env-file", type=str, default=None,
                        help="Path to .env file to load API key/base URL from")

    # Experiment configuration
    parser.add_argument("--variant", "-v", type=str, default="reportagent_large",
                        choices=["reportagent_large", "reportagent_small",
                                 "baseline_single_pass"],
                        help="Experiment variant (default: reportagent_large)")
    parser.add_argument("--config", "-c", type=str,
                        default="config/experiment.json",
                        help="Path to config file")
    parser.add_argument("--dataset", "-d", type=str,
                        default="../dataset/software",
                        help="Path to dataset directory")
    parser.add_argument("--output", "-o", type=str,
                        default="./runs",
                        help="Output directory for run results")

    # Runtime options
    parser.add_argument("--verbose", action="store_true",
                        help="Verbose console output (DEBUG level)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Validate setup without making LLM calls")
    parser.add_argument("--format", "-f", type=str, default="both",
                        choices=["markdown", "word", "both"],
                        help="Output format (default: both)")

    args = parser.parse_args()

    # Resolve paths
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = PROJECT_ROOT / "experiment" / args.config

    dataset_path = Path(args.dataset)
    if not dataset_path.is_absolute():
        dataset_path = PROJECT_ROOT / "experiment" / args.dataset

    output_base = Path(args.output)
    if not output_base.is_absolute():
        output_base = PROJECT_ROOT / "experiment" / args.output

    # Load configuration
    print(f"=== ReportAgent Experiment Runner ===")
    print(f"Config: {config_path}")
    print(f"Dataset: {dataset_path}")

    config = {}
    if config_path.exists():
        config = load_config(config_path)
        print(f"Loaded config with {len(config.get('variants', {}))} variants")

    # Apply variant config
    variant_config = config.get("variants", {}).get(args.variant, {})
    provider = args.provider or variant_config.get("model_backend", "deepseek")
    model = args.model or variant_config.get("model_name")

    # Apply console log level
    if args.verbose:
        config.setdefault("logging", {})["console_level"] = "DEBUG"

    # Pass output format to config for orchestrator
    config["output_format"] = args.format

    print(f"Variant: {args.variant}")
    print(f"Provider: {provider} | Model: {model or '(provider default)'}")
    print(f"Output format: {args.format}")

    # Initialize LLM client
    try:
        llm_client = LLMClient(
            provider=provider,
            model=model,
            api_key=args.api_key,
            api_base=args.api_base,
            env_file=args.env_file,
        )
        print(f"LLM client initialized: {llm_client.provider}/{llm_client.model}")
    except ValueError as e:
        print(f"\n[ERROR] {e}")
        print(f"\nPlease set the required API key environment variable:")
        if provider == "deepseek":
            print("  export DEEPSEEK_API_KEY='your-key-here'")
        elif provider == "openai":
            print("  export OPENAI_API_KEY='your-key-here'")
        elif provider == "anthropic":
            print("  export ANTHROPIC_API_KEY='your-key-here'")
        sys.exit(1)

    if args.dry_run:
        print("\n[Dry run OK] Configuration valid, LLM client initialized.")
        return

    # Determine projects to run
    if args.all:
        project_dirs = sorted([
            d for d in dataset_path.iterdir()
            if d.is_dir() and d.name.startswith("P") and not d.name.startswith("P4_data")
        ])
    else:
        proj_dir = dataset_path / args.project
        if not proj_dir.exists():
            print(f"\n[ERROR] Project not found: {proj_dir}")
            sys.exit(1)
        project_dirs = [proj_dir]

    print(f"\nProjects to run: {len(project_dirs)}")
    for p in project_dirs:
        print(f"  - {p.name}")

    # Run experiments
    results = {}
    for i, project_dir in enumerate(project_dirs):
        print(f"\n{'='*60}")
        print(f"Project {i+1}/{len(project_dirs)}: {project_dir.name}")
        print(f"{'='*60}")

        # Create run directory
        run_dir = setup_run_directory(
            output_base, args.variant, project_dir.name
        )
        print(f"Run directory: {run_dir}")

        # Run orchestrator
        orchestrator = Orchestrator(
            llm_client=llm_client,
            project_dir=project_dir,
            run_dir=run_dir,
            experiment_name=args.variant,
            variant=args.variant,
            config=config,
        )

        run = orchestrator.run()
        results[project_dir.name] = run

        print(f"  Completed: {run.run_id}")
        print(f"  Token usage: {run.total_tokens():,} tokens "
              f"({run.total_input_tokens():,} in / {run.total_output_tokens():,} out)")
        print(f"  LLM calls: {len(run.llm_calls)}")
        print(f"  Agent transitions: {len(run.agent_transitions)}")

    # Final summary
    print(f"\n{'='*60}")
    print(f"ALL EXPERIMENTS COMPLETE")
    print(f"{'='*60}")
    total_tokens = sum(r.total_tokens() for r in results.values())
    total_calls = sum(len(r.llm_calls) for r in results.values())
    print(f"Total projects: {len(results)}")
    print(f"Total token usage: {total_tokens:,}")
    print(f"Total LLM calls: {total_calls}")
    print(f"Results saved under: {output_base}")


if __name__ == "__main__":
    main()
