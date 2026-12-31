from sqlalchemy import JSON, Column, Integer, String, UniqueConstraint

from repository.database import Base


class StreakModel(Base):
    __tablename__ = "streaks"
    __table_args__ = (UniqueConstraint("slot", "created_day", name="uq_streak_slot_day"),)

    id = Column(String(36), primary_key=True)
    slot = Column(Integer, nullable=True, index=True)
    created_day = Column(String(10), nullable=False)
    status = Column(String(20), nullable=False, index=True)
    state = Column(JSON, nullable=False)
