"""SS-030 Telegram verified linking and durable messaging."""
from pathlib import Path
from alembic import op
revision="0031_telegram"
down_revision="0030_a5_copilot"
branch_labels=None
depends_on=None
def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
def downgrade():
    raise RuntimeError("Revoke and dispose messaging state with reviewed forward migration.")
