from alembic import context

import store

with store.engine.begin() as connection:
    context.configure(connection=connection, target_metadata=store.meta)
    with context.begin_transaction():
        context.run_migrations()
