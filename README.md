# PACT-LB - Person 3

This branch contains the Person 3 implementation for the PACT-LB project.

## Components

- `load_generator/`: SMTP mail load generator.
- `logging/`: CSV logger and CSV validator.
- `scenario/`: Experiment scenario runner and timeline.
- `analysis/`: Statistics and plotting tools.
- `scripts/`: Experiment automation script.
- `config/`: Experiment configuration.

## Current implementation status

- Mail load generator: implemented; SMTP integration requires
  the Mininet VIP and SMTP servers to be available.
- CSV logging and validation: implemented.
- Scenario runner: dry-run tested.
- Statistics: tested with sample data.
- Plots: four plot types generated.
- Experiment automation: PASS_DRY_RUN.

Real integrated experiments have not yet been completed.

## Python environment

Activate the project's virtual environment and install the
required dependencies before running the scripts.

## Branch

`thanh`
