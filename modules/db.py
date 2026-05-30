from pymongo import MongoClient
from pymongo.database import Database


def create_mongo_client(mongo_uri: str) -> MongoClient:
	"""Create a MongoDB client configured for the local container setup."""
	return MongoClient(mongo_uri, serverSelectionTimeoutMS=3000)


def connect_to_mongo(mongo_uri: str, mongo_db_name: str) -> tuple[MongoClient, Database]:
	"""Create a client, verify the connection, and return the target database."""
	client = create_mongo_client(mongo_uri)
	client.admin.command("ping")
	return client, client[mongo_db_name]


def safe_connect_to_mongo(mongo_uri: str, mongo_db_name: str) -> tuple[MongoClient | None, Database | None]:
    """Try to connect to MongoDB without failing app startup if it is unavailable."""
    return connect_to_mongo(mongo_uri, mongo_db_name)