from sqlalchemy import Column, String, Text
from database import Base, engine

class CodeSubmission(Base):
    __tablename__ = "submissions"

    id = Column(String,primary_key=True , index =True)
    language =Column(String)
    code= Column(Text)

    status = Column(String, default="Waiting")

    output = Column(Text, nullable=True)

Base.metadata.create_all(bind=engine)
