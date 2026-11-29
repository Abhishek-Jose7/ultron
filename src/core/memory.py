import sqlite3
import json
import os
import time
from datetime import datetime
from src.utils.logger import logger
from src.utils.config import Config

class Memory:
    def __init__(self):
        """Initialize the memory system for Jarvis."""
        self.db_path = os.path.join(Config.DATA_DIR, 'jarvis.db')
        self.initialize_database()
        logger.info("Memory system initialized")

    def initialize_database(self):
        """Create database tables if they don't exist."""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            
            # Create interactions table to store conversation history
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS interactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                user_input TEXT,
                response TEXT,
                context TEXT
            )
            ''')
            
            # Create preferences table to store user preferences
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS preferences (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT,
                key TEXT,
                value TEXT,
                UNIQUE(category, key)
            )
            ''')
            
            # Create reminders table
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT,
                description TEXT,
                due_date TEXT,
                is_completed INTEGER DEFAULT 0,
                created_at TEXT
            )
            ''')
            
            # Create learned_commands table
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS learned_commands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                command_phrase TEXT UNIQUE,
                action_type TEXT,
                action_data TEXT,
                created_at TEXT
            )
            ''')
            
            conn.commit()
            conn.close()
            logger.info("Database initialized successfully")
        except Exception as e:
            logger.error(f"Error initializing database: {str(e)}")
    
    def store_interaction(self, user_input, response, context=None):
        """Store a user interaction in the database."""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            timestamp = datetime.now().isoformat()
            context_json = json.dumps(context) if context else None
            
            cursor.execute(
                "INSERT INTO interactions (timestamp, user_input, response, context) VALUES (?, ?, ?, ?)",
                (timestamp, user_input, response, context_json)
            )
            
            conn.commit()
            conn.close()
            logger.debug(f"Stored interaction: {user_input}")
        except Exception as e:
            logger.error(f"Error storing interaction: {str(e)}")
    
    def get_recent_interactions(self, limit=10):
        """Retrieve recent interactions."""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            
            cursor.execute(
                "SELECT timestamp, user_input, response FROM interactions ORDER BY id DESC LIMIT ?",
                (limit,)
            )
            
            interactions = cursor.fetchall()
            conn.close()
            
            return interactions
        except Exception as e:
            logger.error(f"Error retrieving recent interactions: {str(e)}")
            return []
    
    def set_preference(self, category, key, value):
        """Store a user preference."""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            
            # Convert value to string if it's not already
            if not isinstance(value, str):
                value = json.dumps(value)
            
            cursor.execute(
                "INSERT OR REPLACE INTO preferences (category, key, value) VALUES (?, ?, ?)",
                (category, key, value)
            )
            
            conn.commit()
            conn.close()
            logger.debug(f"Set preference: {category}.{key} = {value}")
        except Exception as e:
            logger.error(f"Error setting preference: {str(e)}")
    
    def get_preference(self, category, key, default=None):
        """Retrieve a user preference."""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            
            cursor.execute(
                "SELECT value FROM preferences WHERE category = ? AND key = ?",
                (category, key)
            )
            
            result = cursor.fetchone()
            conn.close()
            
            if result:
                try:
                    # Try to parse as JSON first
                    return json.loads(result[0])
                except json.JSONDecodeError:
                    # If not valid JSON, return as string
                    return result[0]
            return default
        except Exception as e:
            logger.error(f"Error getting preference: {str(e)}")
            return default
    
    def add_reminder(self, title, description, due_date):
        """Add a new reminder."""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            created_at = datetime.now().isoformat()
            
            cursor.execute(
                "INSERT INTO reminders (title, description, due_date, created_at) VALUES (?, ?, ?, ?)",
                (title, description, due_date, created_at)
            )
            
            reminder_id = cursor.lastrowid
            conn.commit()
            conn.close()
            logger.info(f"Added reminder: {title}")
            return reminder_id
        except Exception as e:
            logger.error(f"Error adding reminder: {str(e)}")
            return None
    
    def get_due_reminders(self):
        """Get all reminders that are due."""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            now = datetime.now().isoformat()
            
            cursor.execute(
                "SELECT id, title, description, due_date FROM reminders WHERE due_date <= ? AND is_completed = 0",
                (now,)
            )
            
            reminders = cursor.fetchall()
            conn.close()
            return reminders
        except Exception as e:
            logger.error(f"Error getting due reminders: {str(e)}")
            return []
    
    def mark_reminder_completed(self, reminder_id):
        """Mark a reminder as completed."""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            
            cursor.execute(
                "UPDATE reminders SET is_completed = 1 WHERE id = ?",
                (reminder_id,)
            )
            
            conn.commit()
            conn.close()
            logger.debug(f"Marked reminder {reminder_id} as completed")
            return True
        except Exception as e:
            logger.error(f"Error marking reminder as completed: {str(e)}")
            return False
    
    def learn_command(self, command_phrase, action_type, action_data):
        """Store a learned command."""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            created_at = datetime.now().isoformat()
            
            # Convert action_data to JSON if it's not already a string
            if not isinstance(action_data, str):
                action_data = json.dumps(action_data)
            
            cursor.execute(
                "INSERT OR REPLACE INTO learned_commands (command_phrase, action_type, action_data, created_at) VALUES (?, ?, ?, ?)",
                (command_phrase.lower(), action_type, action_data, created_at)
            )
            
            conn.commit()
            conn.close()
            logger.info(f"Learned new command: {command_phrase}")
            return True
        except Exception as e:
            logger.error(f"Error learning command: {str(e)}")
            return False
    
    def get_learned_command(self, command_phrase):
        """Retrieve a learned command."""
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            
            cursor.execute(
                "SELECT action_type, action_data FROM learned_commands WHERE command_phrase = ?",
                (command_phrase.lower(),)
            )
            
            result = cursor.fetchone()
            conn.close()
            
            if result:
                action_type, action_data = result
                try:
                    # Try to parse action_data as JSON
                    action_data = json.loads(action_data)
                except json.JSONDecodeError:
                    # If not valid JSON, keep as string
                    pass
                return action_type, action_data
            return None, None
        except Exception as e:
            logger.error(f"Error retrieving learned command: {str(e)}")
            return None, None
    
    def cleanup(self):
        """Perform any necessary cleanup operations."""
        logger.info("Memory system cleanup complete")