import logging
import os
from datetime import datetime
from src.utils.config import Config

def setup_logger():
    """Configure and return a logger instance."""
    # Create logs directory if it doesn't exist
    os.makedirs(Config.LOG_DIR, exist_ok=True)
    
    # Create a logger
    logger = logging.getLogger('jarvis')
    logger.setLevel(getattr(logging, Config.LOG_LEVEL))
    
    # Create handlers
    console_handler = logging.StreamHandler()
    file_handler = logging.FileHandler(
        os.path.join(Config.LOG_DIR, f'jarvis_{datetime.now().strftime("%Y%m%d")}.log')
    )
    
    # Create formatters and add it to handlers
    log_format = logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    console_handler.setFormatter(log_format)
    file_handler.setFormatter(log_format)
    
    # Add handlers to the logger
    logger.addHandler(console_handler)
    logger.addHandler(file_handler)
    
    return logger

# Create a global logger instance
logger = setup_logger() 