"""Run privately as the identity administrator."""
import os
import sys
from .auth import issue_invitation
from .store import Store

if __name__ == "__main__":
    if os.getenv("DATABASE_URL"):
        from .postgres import PostgresStore
        store = PostgresStore(os.environ["DATABASE_URL"], testing=os.getenv("AGENTKERNEL_EXTERNAL_WORKERS")=="true")
    else:
        store = Store()
    print(issue_invitation(store,sys.argv[1]))
