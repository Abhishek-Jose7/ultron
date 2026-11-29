import os
import sounddevice as sd
import numpy as np
import json
from vosk import Model, KaldiRecognizer
import pyttsx3
import threading
import queue
import time
from src.utils.logger import logger
from src.utils.config import Config

class VoiceAssistant:
    def __init__(self, voice_rate: int, voice_volume: int, model_path="model"):
        """Initialize the voice assistant with Vosk."""
        # Initialize TTS engine
        self.engine = pyttsx3.init()
        self.engine.setProperty('rate', voice_rate)
        self.engine.setProperty('volume', voice_volume)

        # Initialize recognizer and model for Vosk
        self.model = Model("model/vosk-model-small-en-in-0.4")  # Load Vosk model
        self.recognizer = KaldiRecognizer(self.model, 16000)

        # Other properties
        self.command_queue = queue.Queue()
        self.is_listening = False
        self.last_command_time = 0
        self.command_cooldown = 0.5
        self.is_speaking = False

    def speak(self, text: str):
        """Speak the given text."""
        try:
            logger.info(f"Speaking: {text}")
            self.is_speaking = True
            self.engine.say(text)
            self.engine.runAndWait()
        except Exception as e:
            logger.error(f"Error in TTS: {e}")
        finally:
            self.is_speaking = False

    def listen(self, duration=5):
        """Capture audio and return recognized text using Vosk."""
        try:
            # Capture audio
            logger.debug("Listening...")
            audio_data = sd.rec(
                int(duration * 16000),
                samplerate=16000,
                channels=1,
                dtype=np.int16
            )
            sd.wait()  # Wait for recording to finish

            # Recognize speech with Vosk
            if self.recognizer.AcceptWaveform(audio_data):
                result = json.loads(self.recognizer.Result())
                text = result.get('text', '')
                logger.info(f"Recognized: {text}")
                return text.lower()
            else:
                logger.debug("Could not understand audio")
        except Exception as e:
            logger.error(f"Microphone access error: {e}")
        return None

    def _listening_loop(self):
        """Main background listening loop."""
        while self.is_listening:
            if self.is_speaking:
                time.sleep(0.1)
                continue

            now = time.time()
            if now - self.last_command_time < self.command_cooldown:
                time.sleep(0.05)
                continue

            text = self.listen()
            if not text:
                continue

            # Check for the wake word
            if Config.WAKE_WORD.lower() in text:
                logger.info("Wake word detected.")
                self.speak("Yes, how can I help you?")
                command = self.listen()
                if command:
                    self.command_queue.put(command)
                    self.last_command_time = time.time()
            else:
                self.command_queue.put(text)
                self.last_command_time = time.time()

            time.sleep(0.05)

    def start_listening(self):
        """Start listening thread."""
        self.speak("JARVIS is online and ready.")
        self.is_listening = True
        threading.Thread(target=self._listening_loop, daemon=True).start()

    def stop_listening(self):
        """Stop listening."""
        self.is_listening = False

    def get_command(self):
        """Fetch command from the queue."""
        try:
            return self.command_queue.get_nowait()
        except queue.Empty:
            return None
