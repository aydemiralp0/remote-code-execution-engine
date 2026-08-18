from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = "postgresql://admin:54789@localhost:5432/sandbox_db"
engine = create_engine(DATABASE_URL)

SessionLocal = sessionmaker(autocommit =False,autoflush=False,bind= engine)

Base = declarative_base()

