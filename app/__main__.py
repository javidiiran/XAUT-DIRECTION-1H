from app.config import Settings
from app.engine0_orchestrator import Orchestrator

def main():
    scanner=Orchestrator(Settings.from_env())
    try:
        scanner.run_forever()
    except KeyboardInterrupt:
        pass
    finally:
        scanner.close()

if __name__ == "__main__":
    main()
