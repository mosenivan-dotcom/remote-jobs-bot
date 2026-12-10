"""vacancy search vector, rankings cache, user vacancies

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# Frozen copy of app.db.models.SEARCH_VECTOR_FUNCTION as of this revision.
SEARCH_VECTOR_FUNCTION = """
CREATE OR REPLACE FUNCTION vacancy_search_vector(title text, skills text[], description text)
RETURNS tsvector LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT setweight(to_tsvector('russian', coalesce(title, '')), 'A')
        || setweight(to_tsvector('russian', coalesce(array_to_string(skills, ' '), '')), 'B')
        || setweight(to_tsvector('russian', coalesce(description, '')), 'C')
$$
"""
DROP_SEARCH_VECTOR_FUNCTION = "DROP FUNCTION IF EXISTS vacancy_search_vector(text, text[], text)"

# revision identifiers, used by Alembic.
revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(SEARCH_VECTOR_FUNCTION)
    op.add_column(
        'vacancies',
        sa.Column(
            'search_tsv',
            postgresql.TSVECTOR(),
            sa.Computed('vacancy_search_vector(title, skills, description)', persisted=True),
            nullable=True,
        ),
    )
    op.create_index(
        'ix_vacancies_search_tsv', 'vacancies', ['search_tsv'], unique=False, postgresql_using='gin'
    )
    op.create_table('vacancy_rankings',
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('profile_version', sa.Integer(), nullable=False),
    sa.Column('vacancy_id', sa.Uuid(), nullable=False),
    sa.Column('rank_version', sa.String(length=160), nullable=False),
    sa.Column('score', sa.SmallInteger(), nullable=False),
    sa.Column('reason', sa.String(length=300), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('score BETWEEN 0 AND 100', name=op.f('ck_vacancy_rankings_score')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_vacancy_rankings_user_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['vacancy_id'], ['vacancies.id'], name=op.f('fk_vacancy_rankings_vacancy_id_vacancies'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', 'profile_version', 'vacancy_id', 'rank_version', name=op.f('pk_vacancy_rankings'))
    )
    op.create_table('user_vacancies',
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('vacancy_id', sa.Uuid(), nullable=False),
    sa.Column('shown_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('feedback', sa.SmallInteger(), nullable=True),
    sa.Column('feedback_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint('feedback IN (-1, 1)', name=op.f('ck_user_vacancies_feedback')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_user_vacancies_user_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['vacancy_id'], ['vacancies.id'], name=op.f('fk_user_vacancies_vacancy_id_vacancies'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', 'vacancy_id', name=op.f('pk_user_vacancies'))
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('user_vacancies')
    op.drop_table('vacancy_rankings')
    op.drop_index('ix_vacancies_search_tsv', table_name='vacancies')
    op.drop_column('vacancies', 'search_tsv')
    op.execute(DROP_SEARCH_VECTOR_FUNCTION)
