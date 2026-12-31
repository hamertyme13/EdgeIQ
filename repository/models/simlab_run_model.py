from sqlalchemy import JSON, Column, String

from repository.database import Base


class SimLabRunModel(Base):
    __tablename__ = "simlab_runs"

    run_id = Column(String(64), primary_key=True)
    created_at = Column(String(50), nullable=False)
    engine_version = Column(String(32), nullable=False)
    inputs = Column(JSON, nullable=False)
    result = Column(JSON, nullable=False)
