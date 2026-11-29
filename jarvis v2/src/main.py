import sys
import signal
from src.utils.config import Config
from src.utils.logger import logger
from src.core.voice import VoiceAssistant
from src.core.brain import Brain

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
        voice = VoiceAssistant(voice_rate=Config.VOICE_RATE, voice_volume=Config.VOICE_VOLUME, model_path="src/model/vosk-model-small-en-in-0.4")
        brain = Brain(voice)
        signal_handler.brain = brain  # Store brain instance for cleanup
        
        # Start voice recognition
        voice.start_listening()
        
        # Run the main loop
        brain.run()
        
    except Exception as e:
        logger.error(f"Fatal error: {str(e)}")
        sys.exit(1)

if __name__ == "__main__":
    main() 