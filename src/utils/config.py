import os
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

class Config:
    # Voice Settings
    WAKE_WORD = "JARVIS"
    VOICE_RATE = 150  # Speech rate
    VOICE_VOLUME = 1.0  # Volume (0.0 to 1.0)
    
    # System Settings
    DEBUG = os.getenv('DEBUG', 'False').lower() == 'true'
    LOG_LEVEL = os.getenv('LOG_LEVEL', 'INFO')
    
    # Feature Flags
    ENABLE_WEATHER = True
    ENABLE_NEWS = True
    ENABLE_CALENDAR = True
    ENABLE_EMAIL = True
    ENABLE_SYSTEM_CONTROL = True
    
    # Paths
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    DATA_DIR = os.path.join(BASE_DIR, 'data')
    LOG_DIR = os.path.join(BASE_DIR, 'logs')
    
    @classmethod
    def validate(cls):
        """Validate that all required configuration is present."""
        # Create necessary directories
        os.makedirs(cls.DATA_DIR, exist_ok=True)
        os.makedirs(cls.LOG_DIR, exist_ok=True) 