import os
from alembic import context
from backend.config import load
from backend.database import Base, Database

config = load(os.environ.get('WOAI_CONFIG'), development=os.environ.get('WOAI_SIMULATION') == '1')
database = Database(config)
with database.engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
