import speech_recognition as sr
import pyttsx3
import threading
import queue
import time
import os
from src.utils.logger import logger
from src.utils.config import Config

class VoiceAssistant:
    def __init__(self):
        # Initialize text-to-speech
        self.engine = pyttsx3.init()
        self.command_queue = queue.Queue()
        self.is_listening = False
        self.is_speaking = False
        self.last_command_time = 0
        self.last_noise_adjustment = 0
        self.command_cooldown = 0.2
        self.continuous_mode = True
        self.ambient_noise_adjusted = False
        self.last_activity_time = time.time()
        self.activity_timeout = 300
        self.current_command = ""
        self.current_status = "Initializing..."
        self.current_response = ""  # Track current response
        self.brain = None
        
        # Configure text-to-speech engine
        self.engine.setProperty('rate', Config.VOICE_RATE)
        self.engine.setProperty('volume', Config.VOICE_VOLUME)
        
        # Get available voices and set a default voice
        voices = self.engine.getProperty('voices')
        if voices:
            self.engine.setProperty('voice', voices[0].id)
        
        # Initialize speech recognition
        try:
            self.recognizer = sr.Recognizer()
            # Enhanced recognition parameters for better sensitivity
            self.recognizer.energy_threshold = 250  # Lower threshold to detect softer speech
            self.recognizer.dynamic_energy_threshold = True
            self.recognizer.dynamic_energy_adjustment_damping = 0.10  # More responsive to changes
            self.recognizer.dynamic_energy_ratio = 1.2  # More sensitive ratio
            self.recognizer.pause_threshold = 0.3  # Shorter pause detection
            self.recognizer.phrase_threshold = 0.2  # More sensitive to phrases
            self.recognizer.non_speaking_duration = 0.2  # Shorter non-speaking duration
            
            # List available microphones
            mics = sr.Microphone.list_microphone_names()
            logger.info("Available microphones:")
            for i, mic in enumerate(mics):
                logger.info(f"Microphone {i}: {mic}")
            
            # Find the Microphone Array device
            mic_index = None
            for i, mic in enumerate(mics):
                if "Microphone Array" in mic:
                    mic_index = i
                    break
            
            if mic_index is not None:
                logger.info(f"Using microphone: {mics[mic_index]}")
                self.microphone = sr.Microphone(device_index=mic_index)
            else:
                logger.info("Using default microphone")
                self.microphone = sr.Microphone()
            
            # Initial ambient noise adjustment
            with self.microphone as source:
                logger.info("Adjusting for ambient noise...")
                self.recognizer.adjust_for_ambient_noise(source, duration=2)
                self.ambient_noise_adjusted = True
                self.last_noise_adjustment = time.time()
            logger.info("Speech recognition initialized successfully")
        except Exception as e:
            logger.error(f"Error initializing speech recognition: {str(e)}")
            raise

    def set_brain(self, brain):
        """Set the brain instance for command processing."""
        self.brain = brain
        logger.info("Brain instance set successfully")

    def speak(self, text):
        """Convert text to speech."""
        try:
            logger.info(f"Speaking: {text}")
            self.is_speaking = True
            self.current_status = f"Speaking: {text}"
            self.current_response = text  # Update current response
            self._update_display()
            self.engine.say(text)
            self.engine.runAndWait()
        except Exception as e:
            logger.error(f"Error in text-to-speech: {str(e)}")
        finally:
            self.is_speaking = False
            self.current_status = "Listening..."
            self._update_display()

    def _update_display(self):
        """Update the display with current status and command."""
        try:
            # Clear the console
            os.system('cls' if os.name == 'nt' else 'clear')
            
            # Show status
            print(f"\nJARVIS Status: {self.current_status}")
            print("=" * 50)
            
            # Show current command if any
            if self.current_command:
                print(f"\nLast Command: {self.current_command}")
                print("-" * 50)
            
            # Show current response if any
            if self.current_response:
                print(f"\nResponse: {self.current_response}")
                print("-" * 50)
            
            # Show speaking status
            if self.is_speaking:
                print("\nSpeaking...")
            
            print("\nPress Ctrl+C to exit")
        except Exception as e:
            logger.error(f"Error updating display: {str(e)}")

    def process_command(self, command):
        """Process a command using the brain."""
        if not self.brain:
            logger.error("Brain not initialized")
            return "I'm sorry, I'm not properly initialized yet."
        
        try:
            logger.info(f"Processing command through brain: {command}")
            response = self.brain.process_command(command)
            if response:
                logger.info(f"Brain response: {response}")
                self.current_response = response
                self._update_display()
                self.speak(response)
            return response
        except Exception as e:
            logger.error(f"Error processing command: {str(e)}")
            error_msg = "I'm sorry, I had trouble processing that command."
            self.current_response = error_msg
            self._update_display()
            return error_msg

    def start_listening(self):
        """Start the continuous listening loop."""
        if not self.brain:
            logger.error("Brain not initialized")
            return
            
        self.is_listening = True
        self.current_status = "Starting up..."
        self._update_display()
        self.speak("JARVIS is online and ready to assist you.")
        
        # Start command processing thread
        command_thread = threading.Thread(target=self._command_processing_loop, daemon=True)
        command_thread.start()
        
        # Main listening loop
        while self.is_listening:
            try:
                with self.microphone as source:
                    current_time = time.time()
                    
                    # Adjust for ambient noise more frequently for better adaptation
                    if (not self.ambient_noise_adjusted or 
                        current_time - self.last_noise_adjustment > 15 or 
                        current_time - self.last_activity_time > self.activity_timeout):
                        try:
                            self.current_status = "Adjusting for ambient noise..."
                            self._update_display()
                            logger.info("Adjusting for ambient noise...")
                            # Shorter duration for more frequent adjustments
                            self.recognizer.adjust_for_ambient_noise(source, duration=0.5)
                            self.last_noise_adjustment = current_time
                            self.ambient_noise_adjusted = True
                            self.last_activity_time = current_time
                            # Reset energy threshold to be more sensitive after adjustment
                            if self.recognizer.energy_threshold > 300:
                                self.recognizer.energy_threshold = 250
                                logger.info(f"Lowered energy threshold to {self.recognizer.energy_threshold}")
                        except Exception as e:
                            logger.error(f"Error adjusting for ambient noise: {str(e)}")
                            continue
                    
                    try:
                        # Show listening status
                        self.current_status = "Listening..."
                        self._update_display()
                        
                        # Listen for audio input with more sensitive parameters
                        audio = self.recognizer.listen(source, timeout=1.5, phrase_time_limit=7)
                        
                        try:
                            # Recognize speech
                            text = self.recognizer.recognize_google(audio, language='en-US')
                            if text:
                                logger.info(f"Recognized: {text}")
                                self.current_command = text
                                self._update_display()
                                current_time = time.time()
                                
                                # Process command if cooldown has passed
                                if current_time - self.last_command_time >= self.command_cooldown:
                                    # Improved wake word detection - check for approximate matches
                                    wake_word_lower = Config.WAKE_WORD.lower()
                                    text_lower = text.lower()
                                    
                                    # Process in continuous mode or if wake word is detected
                                    if self.continuous_mode:
                                        logger.info(f"Adding command to queue in continuous mode: {text}")
                                        self.command_queue.put(text_lower)
                                    elif wake_word_lower in text_lower or self._similar_to_wake_word(text_lower, wake_word_lower):
                                        logger.info(f"Wake word or similar detected, adding command to queue: {text}")
                                        self.command_queue.put(text_lower)
                                        # Provide feedback that wake word was recognized
                                        self.current_status = f"Wake word detected: {text}"
                                    
                                    self.last_command_time = current_time
                                    self.last_activity_time = current_time
                                    self.current_status = "Processing command..."
                                    self._update_display()
                                    
                        except sr.UnknownValueError:
                            # No speech detected, continue listening
                            pass
                        except sr.RequestError as e:
                            logger.error(f"Could not request results: {str(e)}")
                            time.sleep(0.1)
                            continue
                            
                    except sr.WaitTimeoutError:
                        # Timeout is expected, continue listening
                        continue
                    except Exception as e:
                        logger.error(f"Error in listening: {str(e)}")
                        time.sleep(0.1)
                        continue
                        
            except Exception as e:
                logger.error(f"Error in listening loop: {str(e)}")
                time.sleep(0.1)
                continue
    
    def stop_listening(self):
        """Stop the continuous listening loop."""
        self.is_listening = False
        self.current_status = "Stopped"
        self._update_display()
    
    def _similar_to_wake_word(self, text, wake_word):
        """Check if the text contains something similar to the wake word.
        This helps with wake word detection when speech recognition isn't perfect."""
        # Simple similarity check - can be enhanced with more sophisticated algorithms
        # Check if wake word is at least 4 characters
        if len(wake_word) < 4:
            return False
            
        # Check for common misrecognitions
        common_errors = {
            "jarvis": ["jarvi", "jarva", "jarbus", "jarves", "jarvus", "travis", "service", "jarbis", "java"],
            "alexa": ["alex", "alexis", "alexi", "alexia"],
            "siri": ["seri", "siri", "serie", "serious"],
            "cortana": ["cortina", "cortona", "cortada"],
            "computer": ["compute", "commuter", "commute"]
        }
        
        # If wake word is in our common errors dictionary
        if wake_word in common_errors:
            for error in common_errors[wake_word]:
                if error in text:
                    logger.info(f"Detected similar wake word: '{error}' instead of '{wake_word}'")
                    return True
        
        # Check for partial matches (beginning of wake word)
        # For example, if wake word is "jarvis", check for "jarv"
        min_length = min(4, len(wake_word) - 1)  # At least 3 characters or all but one
        wake_word_start = wake_word[:min_length]
        
        # Check if the start of the wake word is in the text
        if wake_word_start in text:
            logger.info(f"Detected partial wake word: '{wake_word_start}' from '{wake_word}'")
            return True
            
        return False
    
    def _command_processing_loop(self):
        """Process commands from the queue."""
        while self.is_listening:
            try:
                # Get command from queue with timeout
                command = self.command_queue.get(timeout=0.1)
                if command:
                    logger.info(f"Processing command from queue: {command}")
                    self.current_status = f"Processing: {command}"
                    self._update_display()
                    
                    # Remove wake word if present
                    wake_word_lower = Config.WAKE_WORD.lower()
                    if wake_word_lower in command:
                        command = command.replace(wake_word_lower, "").strip()
                        logger.info(f"Command after wake word removal: {command}")
                        if not command:  # If only wake word was said
                            self.speak("Yes, how can I help you?")
                            continue
                    # Also check for similar wake words
                    elif self._similar_to_wake_word(command, wake_word_lower):
                        # Try to extract the command by removing the part that might be the wake word
                        for word in command.split():
                            if self._similar_to_wake_word(word, wake_word_lower):
                                command = command.replace(word, "").strip()
                                logger.info(f"Command after similar wake word removal: {command}")
                                break
                        if not command:  # If only wake word was said
                            self.speak("Yes, how can I help you?")
                            continue
                    
                    # Process the command using the brain
                    response = self.process_command(command)
                    if response:
                        logger.info(f"Command processed with response: {response}")
                        
            except queue.Empty:
                # No commands in queue, continue checking
                continue
            except Exception as e:
                logger.error(f"Error processing command: {str(e)}")
                continue
    
    def get_command(self):
        """Get the next command from the queue."""
        try:
            command = self.command_queue.get_nowait()
            if command:
                logger.info(f"Retrieved command from queue: {command}")
                # Remove wake word if present
                if Config.WAKE_WORD.lower() in command:
                    command = command.replace(Config.WAKE_WORD.lower(), "").strip()
                    logger.info(f"Command after wake word removal: {command}")
            return command
        except queue.Empty:
            return None