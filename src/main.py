import os
import sys
import signal
from src.utils.config import Config
from src.utils.logger import logger
from src.core.voice import VoiceAssistant
from src.core.brain import Brain
from src.core.memory import Memory
from src.features.system_control import SystemControl
from src.features.web_search import WebSearch
from src.features.calendar import Calendar
from src.features.email import EmailClient

# Check for .env file
if not os.path.exists('.env'):
    print("Error: .env file is missing. Please create a .env file with your API keys.")
    sys.exit(1)
def signal_handler(signum, frame):
    """Handle shutdown signals gracefully."""
    logger.info("Received shutdown signal")
    if hasattr(signal_handler, 'brain'):
        signal_handler.brain.cleanup()
    sys.exit(0)

def main():
    try:
        # Validate configuration
        Config.validate()
        
        # Set up signal handlers
        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)
        
        # Initialize components
        logger.info("Initializing Jarvis components...")
        
        # Initialize memory system
        memory = Memory()
        
        # Initialize feature modules
        system_control = SystemControl()
        web_search = WebSearch()
        calendar = Calendar()
        email_client = EmailClient()
        
        # Initialize core components
        voice = VoiceAssistant()
        brain = Brain(voice)
        
        # Set up component references
        voice.set_brain(brain)  # Set the brain in the voice assistant
        brain.set_memory(memory)  # Set memory in brain
        brain.set_system_control(system_control)  # Set system control in brain
        brain.set_web_search(web_search)  # Set web search in brain
        brain.set_calendar(calendar)  # Set calendar in brain
        brain.set_email(email_client)  # Set email in brain
        
        signal_handler.brain = brain  # Store brain instance for cleanup
        
        logger.info("All components initialized successfully")
        logger.info(f"Wake word is set to '{Config.WAKE_WORD}'")
        
        # Start voice recognition
        voice.start_listening()
        
        # Run the main loop
        brain.run()
        
    except Exception as e:
        logger.error(f"Fatal error: {str(e)}")
        sys.exit(1)

if __name__ == "__main__":
    main() 
# Check for sounddevice package
try:
    import sounddevice
except ImportError:
    print("Error: sounddevice package is not installed. Please install it using 'pip install sounddevice'.")
    sys.exit(1)

if __name__ == "__main__":
    main()