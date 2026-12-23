from app.config import Settings
from app.engine0_orchestrator import Orchestrator

if __name__ == '__main__':
    Orchestrator(Settings.from_env()).run_once()
