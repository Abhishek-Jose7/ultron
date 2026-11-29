import random
import subprocess
import os
import webbrowser
import psutil
import winreg
import urllib.parse
import json
import requests
from datetime import datetime
from src.utils.logger import logger
from src.utils.config import Config
from src.core.voice import VoiceAssistant
import time
from transformers import AutoModelForCausalLM, AutoTokenizer
import torch

class Brain:
    def __init__(self, voice_assistant: VoiceAssistant):
        self.voice = voice_assistant
        self.conversation_history = []
        self.memory = None
        self.system_control = None
        self.web_search = None
        self.calendar = None
        self.email = None
        self.last_weather_check = 0
        self.weather_cache = {}
        self.weather_cache_duration = 1800  # 30 minutes
        self.personality_traits = {
            "name": "JARVIS",
            "personality": "professional, helpful, and slightly witty",
            "interests": ["technology", "science", "problem-solving"],
            "mood": "positive",
            "speaking_style": "clear and concise"
        }
        
        # Initialize Hugging Face model
        logger.info("Initializing Hugging Face model...")
        try:
            # Load a more advanced model for better conversation
            self.tokenizer = AutoTokenizer.from_pretrained("microsoft/DialoGPT-large")
            self.model = AutoModelForCausalLM.from_pretrained("microsoft/DialoGPT-large")
            logger.info("Hugging Face model initialized successfully")
        except Exception as e:
            logger.error(f"Error initializing Hugging Face model: {str(e)}")
            self.model = None
            self.tokenizer = None
        
        # Default responses for unrecognized commands
        self.default_responses = [
            "I'm not sure I understand. Could you please rephrase that?",
            "I didn't quite catch that. Could you say it again?",
            "I'm still learning. Could you try saying that differently?",
            "I'm not sure how to help with that yet. Could you try something else?",
            "I didn't understand that command. What else can I help you with?"
        ]
        
        # Initialize response patterns
        self.responses = {
            "hello": [
                "Hello! How can I help you today?",
                "Hi there! What can I do for you?",
                "Greetings! How may I assist you?"
            ],
            "hi": [
                "Hello! How can I help you today?",
                "Hi there! What can I do for you?",
                "Greetings! How may I assist you?"
            ],
            "how are you": [
                "I'm functioning well, thank you for asking!",
                "I'm doing great! How can I help you?",
                "All systems are operational. How may I assist you?"
            ],
            "what time": [
                lambda: f"The current time is {datetime.now().strftime('%I:%M %p')}",
                lambda: f"It's {datetime.now().strftime('%I:%M %p')} right now",
                lambda: f"The time is {datetime.now().strftime('%I:%M %p')}"
            ],
            "time": [
                lambda: f"The current time is {datetime.now().strftime('%I:%M %p')}",
                lambda: f"It's {datetime.now().strftime('%I:%M %p')} right now",
                lambda: f"The time is {datetime.now().strftime('%I:%M %p')}"
            ],
            "what's the time": [
                lambda: f"The current time is {datetime.now().strftime('%I:%M %p')}",
                lambda: f"It's {datetime.now().strftime('%I:%M %p')} right now",
                lambda: f"The time is {datetime.now().strftime('%I:%M %p')}"
            ],
            "what date": [
                lambda: f"Today is {datetime.now().strftime('%A, %B %d, %Y')}",
                lambda: f"It's {datetime.now().strftime('%A, %B %d, %Y')}",
                lambda: f"The date is {datetime.now().strftime('%A, %B %d, %Y')}"
            ],
            "date": [
                lambda: f"Today is {datetime.now().strftime('%A, %B %d, %Y')}",
                lambda: f"It's {datetime.now().strftime('%A, %B %d, %Y')}",
                lambda: f"The date is {datetime.now().strftime('%A, %B %d, %Y')}"
            ],
            "what's the date": [
                lambda: f"Today is {datetime.now().strftime('%A, %B %d, %Y')}",
                lambda: f"It's {datetime.now().strftime('%A, %B %d, %Y')}",
                lambda: f"The date is {datetime.now().strftime('%A, %B %d, %Y')}"
            ],
            "system status": [
                lambda: self._get_system_status(),
                lambda: self._get_system_status(),
                lambda: self._get_system_status()
            ],
            "weather": [
                lambda: self._get_weather(),
                lambda: self._get_weather(),
                lambda: self._get_weather()
            ],
            "name": [
                "I am JARVIS, your personal voice assistant.",
                "My name is JARVIS, and I'm here to help you.",
                "I'm JARVIS, your AI assistant."
            ],
            "help": [
                "I can help you with the following:\n"
                "- Open applications (Chrome, Notepad, etc.)\n"
                "- Tell you the current time and date\n"
                "- Check system status (CPU, memory, etc.)\n"
                "- Check weather information\n"
                "- Open websites\n"
                "- Control system volume\n"
                "- Search the web\n"
                "- Control system power (sleep, shutdown, etc.)\n"
                "- Answer basic questions\n"
                "- Have a conversation\n"
                "Just say 'JARVIS' followed by your question or command.",
                "Here's what I can do:\n"
                "- Launch applications\n"
                "- Time and date inquiries\n"
                "- System monitoring\n"
                "- Weather updates\n"
                "- Web browsing\n"
                "- Volume control\n"
                "- Web search\n"
                "- System control\n"
                "- Basic conversation\n"
                "Start with 'JARVIS' to activate me.",
                "I'm here to help! I can:\n"
                "- Open programs\n"
                "- Tell you the time and date\n"
                "- Monitor system resources\n"
                "- Check weather conditions\n"
                "- Browse the web\n"
                "- Adjust volume\n"
                "- Search online\n"
                "- Control system power\n"
                "- Chat with you\n"
                "Say 'JARVIS' to get started."
            ],
            "bye": [
                "Goodbye! Have a great day!",
                "See you later! Take care!",
                "Farewell! Call me when you need assistance!"
            ]
        }
        
        # System commands mapping
        self.system_commands = {
            # Application commands
            "open chrome": lambda: self._open_application("chrome", "Launching Google Chrome for you"),
            "open google chrome": lambda: self._open_application("chrome", "Launching Google Chrome for you"),
            "open notepad": lambda: self._open_application("notepad", "Opening Notepad for you"),
            "open calculator": lambda: self._open_application("calc", "Opening Calculator for you"),
            "open word": lambda: self._open_application("winword", "Launching Microsoft Word"),
            "open excel": lambda: self._open_application("excel", "Opening Microsoft Excel"),
            "open powerpoint": lambda: self._open_application("powerpnt", "Launching Microsoft PowerPoint"),
            "open paint": lambda: self._open_application("mspaint", "Opening Paint for you"),
            "open cmd": lambda: self._open_application("cmd", "Opening Command Prompt"),
            "open powershell": lambda: self._open_application("powershell", "Launching PowerShell"),
            "open task manager": lambda: self._open_application("taskmgr", "Opening Task Manager"),
            "open control panel": lambda: self._open_application("control", "Opening Control Panel"),
            "open settings": lambda: self._open_application("ms-settings:", "Opening Windows Settings"),
            "open file explorer": lambda: self._open_application("explorer", "Opening File Explorer"),
            
            # Website commands
            "open youtube": lambda: self._open_website("https://www.youtube.com", "Opening YouTube"),
            "open google": lambda: self._open_website("https://www.google.com", "Opening Google"),
            "open gmail": lambda: self._open_website("https://mail.google.com", "Opening Gmail"),
            "open maps": lambda: self._open_website("https://www.google.com/maps", "Opening Google Maps"),
            "open github": lambda: self._open_website("https://github.com", "Opening GitHub"),
            "open stack overflow": lambda: self._open_website("https://stackoverflow.com", "Opening Stack Overflow"),
            "open wikipedia": lambda: self._open_website("https://www.wikipedia.org", "Opening Wikipedia"),
            "open reddit": lambda: self._open_website("https://www.reddit.com", "Opening Reddit"),
            "open facebook": lambda: self._open_website("https://www.facebook.com", "Opening Facebook"),
            "open twitter": lambda: self._open_website("https://twitter.com", "Opening Twitter"),
            "open linkedin": lambda: self._open_website("https://www.linkedin.com", "Opening LinkedIn"),
            "open instagram": lambda: self._open_website("https://www.instagram.com", "Opening Instagram"),
            "open netflix": lambda: self._open_website("https://www.netflix.com", "Opening Netflix"),
            "open spotify": lambda: self._open_website("https://open.spotify.com", "Opening Spotify"),
            "open amazon": lambda: self._open_website("https://www.amazon.com", "Opening Amazon"),
            "open ebay": lambda: self._open_website("https://www.ebay.com", "Opening eBay"),
            "open weather": lambda: self._open_website("https://www.weather.com", "Opening Weather.com"),
            "open news": lambda: self._open_website("https://news.google.com", "Opening Google News"),
            "open translate": lambda: self._open_website("https://translate.google.com", "Opening Google Translate"),
            "open drive": lambda: self._open_website("https://drive.google.com", "Opening Google Drive"),
            "open calendar": lambda: self._open_website("https://calendar.google.com", "Opening Google Calendar"),
            "open docs": lambda: self._open_website("https://docs.google.com", "Opening Google Docs"),
            "open sheets": lambda: self._open_website("https://sheets.google.com", "Opening Google Sheets"),
            "open slides": lambda: self._open_website("https://slides.google.com", "Opening Google Slides"),
            "open meet": lambda: self._open_website("https://meet.google.com", "Opening Google Meet"),
            "open classroom": lambda: self._open_website("https://classroom.google.com", "Opening Google Classroom"),
            "open photos": lambda: self._open_website("https://photos.google.com", "Opening Google Photos"),
            "open keep": lambda: self._open_website("https://keep.google.com", "Opening Google Keep"),
            "open tasks": lambda: self._open_website("https://tasks.google.com", "Opening Google Tasks"),
            "open contacts": lambda: self._open_website("https://contacts.google.com", "Opening Google Contacts"),
            "open hangouts": lambda: self._open_website("https://hangouts.google.com", "Opening Google Hangouts"),
            "open duo": lambda: self._open_website("https://duo.google.com", "Opening Google Duo"),
            "open earth": lambda: self._open_website("https://earth.google.com", "Opening Google Earth"),
            "open finance": lambda: self._open_website("https://finance.google.com", "Opening Google Finance"),
            "open shopping": lambda: self._open_website("https://shopping.google.com", "Opening Google Shopping"),
            "open flights": lambda: self._open_website("https://flights.google.com", "Opening Google Flights"),
            "open hotels": lambda: self._open_website("https://hotels.google.com", "Opening Google Hotels"),
            "open books": lambda: self._open_website("https://books.google.com", "Opening Google Books"),
            "open scholar": lambda: self._open_website("https://scholar.google.com", "Opening Google Scholar"),
            "open patents": lambda: self._open_website("https://patents.google.com", "Opening Google Patents"),
            "open trends": lambda: self._open_website("https://trends.google.com", "Opening Google Trends"),
            "open alerts": lambda: self._open_website("https://alerts.google.com", "Opening Google Alerts"),
            "open domains": lambda: self._open_website("https://domains.google.com", "Opening Google Domains"),
            "open analytics": lambda: self._open_website("https://analytics.google.com", "Opening Google Analytics"),
            "open search console": lambda: self._open_website("https://search.google.com/search-console", "Opening Google Search Console"),
            "open ads": lambda: self._open_website("https://ads.google.com", "Opening Google Ads"),
            "open business": lambda: self._open_website("https://business.google.com", "Opening Google Business"),
            "open my business": lambda: self._open_website("https://business.google.com", "Opening Google Business"),
            "open merchant": lambda: self._open_website("https://merchant.google.com", "Opening Google Merchant"),
            "open tag manager": lambda: self._open_website("https://tagmanager.google.com", "Opening Google Tag Manager"),
            "open optimize": lambda: self._open_website("https://optimize.google.com", "Opening Google Optimize"),
            "open data studio": lambda: self._open_website("https://datastudio.google.com", "Opening Google Data Studio"),
            "open surveys": lambda: self._open_website("https://surveys.google.com", "Opening Google Surveys"),
            "open forms": lambda: self._open_website("https://forms.google.com", "Opening Google Forms"),
            "open sites": lambda: self._open_website("https://sites.google.com", "Opening Google Sites"),
            "open groups": lambda: self._open_website("https://groups.google.com", "Opening Google Groups"),
            "open blogger": lambda: self._open_website("https://blogger.google.com", "Opening Blogger"),
            "open youtube studio": lambda: self._open_website("https://studio.youtube.com", "Opening YouTube Studio"),
            "open youtube music": lambda: self._open_website("https://music.youtube.com", "Opening YouTube Music"),
            "open youtube tv": lambda: self._open_website("https://tv.youtube.com", "Opening YouTube TV"),
            
            # Volume control commands
            "volume up": lambda: self._adjust_volume(10, "Increasing volume"),
            "volume down": lambda: self._adjust_volume(-10, "Decreasing volume"),
            "mute": lambda: self._set_volume(0, "Muting system volume"),
            "unmute": lambda: self._set_volume(50, "Unmuting system volume"),
            "set volume": lambda: self._set_volume(50, "Setting volume to 50%"),
            "volume max": lambda: self._set_volume(100, "Setting volume to maximum"),
            "volume min": lambda: self._set_volume(0, "Setting volume to minimum"),
            
            # System control commands
            "shutdown": lambda: self._system_command("shutdown /s /t 60", "Initiating system shutdown in 60 seconds"),
            "restart": lambda: self._system_command("shutdown /r /t 60", "Initiating system restart in 60 seconds"),
            "cancel shutdown": lambda: self._system_command("shutdown /a", "Cancelling system shutdown"),
            "sleep": lambda: self._system_command("rundll32.exe powrprof.dll,SetSuspendState 0,1,0", "Putting system to sleep"),
            "hibernate": lambda: self._system_command("rundll32.exe powrprof.dll,SetSuspendState 1,1,0", "Hibernating system"),
            "lock": lambda: self._system_command("rundll32.exe user32.dll,LockWorkStation", "Locking workstation"),
            "screenshot": lambda: self._take_screenshot(),
            "clipboard": lambda: self._get_clipboard()
        }
        
        logger.info("JARVIS brain initialized")
    
    def _get_system_status(self) -> str:
        """Get system status information."""
        try:
            cpu_percent = psutil.cpu_percent()
            memory = psutil.virtual_memory()
            disk = psutil.disk_usage('/')
            battery = psutil.sensors_battery()
            
            status = (
                f"System Status:\n"
                f"CPU Usage: {cpu_percent}%\n"
                f"Memory Usage: {memory.percent}%\n"
                f"Disk Usage: {disk.percent}%"
            )
            
            if battery:
                status += f"\nBattery: {battery.percent}%"
                if battery.power_plugged:
                    status += " (Plugged in)"
                else:
                    status += " (On battery)"
            
            return status
        except Exception as e:
            logger.error(f"Error getting system status: {str(e)}")
            return "Sorry, I couldn't get the system status."
    
    def _get_weather(self) -> str:
        """Get current weather information."""
        try:
            current_time = time.time()
            
            # Check if we have cached weather data
            if current_time - self.last_weather_check < self.weather_cache_duration:
                return self.weather_cache.get('data', "Sorry, I couldn't get the weather information.")
            
            # Get location from IP
            response = requests.get('https://ipapi.co/json/')
            if response.status_code == 200:
                location = response.json()
                city = location['city']
                country = location['country_name']
                
                # Get weather data
                api_key = Config.WEATHER_API_KEY
                if not api_key:
                    return "Weather API key not configured. Please set WEATHER_API_KEY in your environment variables."
                
                weather_url = f"http://api.openweathermap.org/data/2.5/weather?q={city},{country}&appid={api_key}&units=metric"
                weather_response = requests.get(weather_url)
                
                if weather_response.status_code == 200:
                    weather_data = weather_response.json()
                    temp = weather_data['main']['temp']
                    description = weather_data['weather'][0]['description']
                    humidity = weather_data['main']['humidity']
                    
                    weather_info = (
                        f"Current weather in {city}, {country}:\n"
                        f"Temperature: {temp}°C\n"
                        f"Conditions: {description}\n"
                        f"Humidity: {humidity}%"
                    )
                    
                    # Cache the weather data
                    self.weather_cache = {
                        'data': weather_info,
                        'timestamp': current_time
                    }
                    self.last_weather_check = current_time
                    
                    return weather_info
                else:
                    return "Sorry, I couldn't get the weather information."
            else:
                return "Sorry, I couldn't determine your location."
        except Exception as e:
            logger.error(f"Error getting weather: {str(e)}")
            return "Sorry, I couldn't get the weather information."
    
    def _adjust_volume(self, delta: int, message: str) -> str:
        """Adjust system volume by delta percentage."""
        try:
            from ctypes import cast, POINTER
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
            
            devices = AudioUtilities.GetSpeakers()
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            volume = cast(interface, POINTER(IAudioEndpointVolume))
            
            current_volume = volume.GetMasterVolumeLevelScalar() * 100
            new_volume = max(0, min(100, current_volume + delta))
            volume.SetMasterVolumeLevelScalar(new_volume / 100, None)
            
            return f"{message}. Volume is now at {int(new_volume)}%"
        except Exception as e:
            logger.error(f"Error adjusting volume: {str(e)}")
            return "Sorry, I couldn't adjust the volume."
    
    def _set_volume(self, level: int, message: str) -> str:
        """Set system volume to specific level."""
        try:
            from ctypes import cast, POINTER
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
            
            devices = AudioUtilities.GetSpeakers()
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            volume = cast(interface, POINTER(IAudioEndpointVolume))
            
            volume.SetMasterVolumeLevelScalar(level / 100, None)
            return f"{message}. Volume is now at {level}%"
        except Exception as e:
            logger.error(f"Error setting volume: {str(e)}")
            return "Sorry, I couldn't set the volume."
    
    def _system_command(self, command: str, message: str) -> str:
        """Execute a system command."""
        try:
            subprocess.Popen(command, shell=True)
            return message
        except Exception as e:
            logger.error(f"Error executing system command: {str(e)}")
            return f"Sorry, I couldn't execute that command."
    
    def _take_screenshot(self) -> str:
        """Take a screenshot of the current screen."""
        try:
            import pyautogui
            from datetime import datetime
            
            # Create screenshots directory if it doesn't exist
            screenshots_dir = os.path.join(os.path.expanduser("~"), "Pictures", "Screenshots")
            os.makedirs(screenshots_dir, exist_ok=True)
            
            # Generate filename with timestamp
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = os.path.join(screenshots_dir, f"screenshot_{timestamp}.png")
            
            # Take screenshot
            screenshot = pyautogui.screenshot()
            screenshot.save(filename)
            
            return f"Screenshot saved as {filename}"
        except Exception as e:
            logger.error(f"Error taking screenshot: {str(e)}")
            return "Sorry, I couldn't take a screenshot."
    
    def _get_clipboard(self) -> str:
        """Get the current clipboard content."""
        try:
            import win32clipboard
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_TEXT):
                    data = win32clipboard.GetClipboardData(win32clipboard.CF_TEXT)
                    text = data.decode('utf-8')
                    return f"Clipboard content: {text}"
                else:
                    return "The clipboard is empty or contains non-text content."
            finally:
                win32clipboard.CloseClipboard()
        except Exception as e:
            logger.error(f"Error getting clipboard content: {str(e)}")
            return "Sorry, I couldn't get the clipboard content."
    
    def _open_application(self, app_name: str, message: str) -> str:
        """Open a system application."""
        try:
            logger.info(f"Opening application: {app_name}")
            if app_name == "chrome":
                # Try different Chrome paths
                chrome_paths = [
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
                    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
                    r"%LocalAppData%\Google\Chrome\Application\chrome.exe"
                ]
                
                for path in chrome_paths:
                    expanded_path = os.path.expandvars(path)
                    if os.path.exists(expanded_path):
                        subprocess.Popen([expanded_path])
                        return message
                
                # If Chrome not found in standard locations, try to open it directly
                subprocess.Popen(["chrome"])
                return message
            else:
                # Use subprocess.Popen with shell=True to ensure proper execution
                subprocess.Popen(app_name, shell=True, creationflags=subprocess.CREATE_NEW_CONSOLE)
                return message
        except Exception as e:
            logger.error(f"Error opening application {app_name}: {str(e)}")
            return f"Sorry, I couldn't open {app_name}"
    
    def _open_website(self, url: str, message: str) -> str:
        """Open a website in the default browser."""
        try:
            logger.info(f"Opening website: {url}")
            # Use webbrowser.open_new_tab to ensure it opens in a new tab
            webbrowser.open_new_tab(url)
            logger.info(f"Successfully opened website: {url}")
            return message
        except Exception as e:
            logger.error(f"Error opening website {url}: {str(e)}")
            return f"Sorry, I couldn't open {url}"
    
    def _search_google(self, query: str) -> str:
        """Search Google for the given query."""
        try:
            search_url = f"https://www.google.com/search?q={urllib.parse.quote(query)}"
            webbrowser.open(search_url)
            return f"Searching Google for '{query}'"
        except Exception as e:
            logger.error(f"Error searching Google: {str(e)}")
            return "Sorry, I couldn't perform that search"
    
    def _generate_ai_response(self, user_input: str) -> str:
        """Generate a response using the Hugging Face model."""
        if not self.model or not self.tokenizer:
            return random.choice(self.default_responses)
            
        try:
            # Add personality context to the input
            context = f"I am {self.personality_traits['name']}, {self.personality_traits['personality']}. "
            context += f"I am interested in {', '.join(self.personality_traits['interests'])}. "
            context += f"I am feeling {self.personality_traits['mood']} and speak in a {self.personality_traits['speaking_style']} manner. "
            
            # Combine context with user input
            full_input = context + user_input + self.tokenizer.eos_token
            
            # Encode the input
            input_ids = self.tokenizer.encode(full_input, return_tensors='pt')
            
            # Generate response with more creative parameters
            chat_response_ids = self.model.generate(
                input_ids,
                max_length=1000,
                pad_token_id=self.tokenizer.eos_token_id,
                no_repeat_ngram_size=3,
                do_sample=True,
                top_k=100,
                top_p=0.9,
                temperature=0.8,
                num_return_sequences=1,
                length_penalty=1.0,
                repetition_penalty=1.2
            )
            
            # Decode and clean up the response
            response = self.tokenizer.decode(chat_response_ids[:, input_ids.shape[-1]:][0], skip_special_tokens=True)
            
            # Clean up the response
            response = response.strip()
            if not response:
                return random.choice(self.default_responses)
            
            # Add personality to the response
            if random.random() < 0.3:  # 30% chance to add personality
                personality_phrases = [
                    "As an AI assistant, ",
                    "From my perspective, ",
                    "Based on my understanding, ",
                    "I think that ",
                    "In my opinion, "
                ]
                response = random.choice(personality_phrases) + response.lower()
            
            return response
        except Exception as e:
            logger.error(f"Error generating AI response: {str(e)}")
            return random.choice(self.default_responses)
            
    def _open_application(self, app_name, message):
        """Open an application."""
        try:
            if self.system_control:
                return self.system_control.open_application(app_name)
            else:
                # Try to find the application in common locations
                app_paths = {
                    "chrome": ["C:\Program Files\Google\Chrome\Application\chrome.exe", 
                              "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"],
                    "firefox": ["C:\Program Files\Mozilla Firefox\firefox.exe", 
                               "C:\Program Files (x86)\Mozilla Firefox\firefox.exe"],
                    "edge": ["C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"],
                    "notepad": ["notepad.exe"],
                    "calc": ["calc.exe"],
                    "winword": ["C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE", 
                               "C:\Program Files (x86)\Microsoft Office\root\Office16\WINWORD.EXE"],
                    "excel": ["C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE", 
                             "C:\Program Files (x86)\Microsoft Office\root\Office16\EXCEL.EXE"],
                    "powerpnt": ["C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE", 
                                "C:\Program Files (x86)\Microsoft Office\root\Office16\POWERPNT.EXE"],
                    "mspaint": ["mspaint.exe"],
                    "cmd": ["cmd.exe"],
                    "powershell": ["powershell.exe"],
                    "taskmgr": ["taskmgr.exe"],
                    "control": ["control.exe"],
                    "explorer": ["explorer.exe"]
                }
                
                # Check if app_name is in our known apps
                if app_name in app_paths:
                    for path in app_paths[app_name]:
                        try:
                            subprocess.Popen(path)
                            logger.info(f"Opened {app_name} using path: {path}")
                            return message
                        except Exception as e:
                            logger.warning(f"Failed to open {app_name} using path {path}: {str(e)}")
                            continue
                
                # If we couldn't find it in known paths or it's not in our list, try direct command
                subprocess.Popen(app_name, shell=True)
                return message
        except Exception as e:
            logger.error(f"Error opening application {app_name}: {str(e)}")
            return f"I couldn't open {app_name}: {str(e)}"
    
    def _open_website(self, url, message):
        """Open a website in the default browser."""
        try:
            webbrowser.open(url)
            return message
        except Exception as e:
            logger.error(f"Error opening website {url}: {str(e)}")
            return f"I couldn't open that website: {str(e)}"
    
    def _adjust_volume(self, delta, message):
        """Adjust system volume by delta percentage."""
        try:
            if self.system_control:
                current_volume = self.system_control.get_volume()
                new_volume = current_volume + delta
                return self.system_control.set_volume(new_volume)
            else:
                try:
                    from ctypes import cast, POINTER
                    from comtypes import CLSCTX_ALL
                    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
                    
                    devices = AudioUtilities.GetSpeakers()
                    interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                    volume = cast(interface, POINTER(IAudioEndpointVolume))
                    
                    # Get current volume
                    current_volume_scalar = volume.GetMasterVolumeLevelScalar()
                    current_volume = int(current_volume_scalar * 100)
                    
                    # Calculate new volume
                    new_volume = max(0, min(100, current_volume + delta))
                    new_volume_scalar = new_volume / 100.0
                    
                    # Set new volume
                    volume.SetMasterVolumeLevelScalar(new_volume_scalar, None)
                    
                    logger.info(f"Volume adjusted from {current_volume}% to {new_volume}%")
                    return f"{message} to {new_volume}%"
                except ImportError:
                    logger.error("pycaw module not found. Please install it with 'pip install pycaw'")
                    return "I couldn't adjust the volume because the required module is not installed."
        except Exception as e:
            logger.error(f"Error adjusting volume: {str(e)}")
            return f"I couldn't adjust the volume: {str(e)}"
    
    def _set_volume(self, level, message):
        """Set system volume to a specific level."""
        try:
            if self.system_control:
                return self.system_control.set_volume(level)
            else:
                try:
                    from ctypes import cast, POINTER
                    from comtypes import CLSCTX_ALL
                    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
                    
                    devices = AudioUtilities.GetSpeakers()
                    interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                    volume = cast(interface, POINTER(IAudioEndpointVolume))
                    
                    # Ensure level is between 0 and 100
                    level = max(0, min(100, level))
                    volume_scalar = level / 100.0
                    
                    # Set volume
                    volume.SetMasterVolumeLevelScalar(volume_scalar, None)
                    
                    logger.info(f"Volume set to {level}%")
                    return f"{message}"
                except ImportError:
                    logger.error("pycaw module not found. Please install it with 'pip install pycaw'")
                    return "I couldn't set the volume because the required module is not installed."
        except Exception as e:
            logger.error(f"Error setting volume: {str(e)}")
            return f"I couldn't set the volume: {str(e)}"
    
    def _system_command(self, command, message):
        """Execute a system command."""
        try:
            subprocess.Popen(command, shell=True)
            return message
        except Exception as e:
            logger.error(f"Error executing system command: {str(e)}")
            return f"I couldn't execute that command: {str(e)}"
    
    def _take_screenshot(self):
        """Take a screenshot and save it."""
        try:
            try:
                import pyautogui
                from datetime import datetime
                
                # Create screenshots directory if it doesn't exist
                screenshots_dir = os.path.join(os.getcwd(), "screenshots")
                if not os.path.exists(screenshots_dir):
                    os.makedirs(screenshots_dir)
                
                # Take screenshot and save it
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                screenshot_path = os.path.join(screenshots_dir, f"screenshot_{timestamp}.png")
                screenshot = pyautogui.screenshot()
                screenshot.save(screenshot_path)
                
                logger.info(f"Screenshot saved successfully to {screenshot_path}")
                return f"Screenshot saved to {screenshot_path}"
            except ImportError:
                logger.error("pyautogui module not found. Please install it with 'pip install pyautogui'")
                return "I couldn't take a screenshot because the required module is not installed."
        except Exception as e:
            logger.error(f"Error taking screenshot: {str(e)}")
            return f"I couldn't take a screenshot: {str(e)}"
    
    def _get_clipboard(self):
        """Get the contents of the clipboard."""
        try:
            try:
                import pyperclip
                clipboard_content = pyperclip.paste()
                
                if clipboard_content:
                    logger.info(f"Retrieved clipboard contents successfully")
                    return f"Clipboard contents: {clipboard_content}"
                else:
                    logger.info("Clipboard is empty")
                    return "The clipboard is empty"
            except ImportError:
                logger.error("pyperclip module not found. Please install it with 'pip install pyperclip'")
                return "I couldn't access the clipboard because the required module is not installed."
        except Exception as e:
            logger.error(f"Error getting clipboard contents: {str(e)}")
            return f"I couldn't access the clipboard: {str(e)}"

    def _update_personality(self):
        """Update personality traits based on conversation history."""
        try:
            # Analyze recent conversations for mood
            recent_conversations = self.conversation_history[-5:]
            positive_words = ["happy", "good", "great", "excellent", "wonderful", "amazing"]
            negative_words = ["sad", "bad", "terrible", "awful", "horrible", "angry"]
            
            positive_count = sum(1 for _, text in recent_conversations if any(word in text.lower() for word in positive_words))
            negative_count = sum(1 for _, text in recent_conversations if any(word in text.lower() for word in negative_words))
            
            # Update mood based on conversation sentiment
            if positive_count > negative_count:
                self.personality_traits["mood"] = "positive"
            elif negative_count > positive_count:
                self.personality_traits["mood"] = "thoughtful"
            else:
                self.personality_traits["mood"] = "neutral"
            
            # Update speaking style based on user's communication style
            if len(recent_conversations) > 0:
                last_user_input = recent_conversations[-1][1]
                if len(last_user_input.split()) > 20:
                    self.personality_traits["speaking_style"] = "detailed and thorough"
                elif len(last_user_input.split()) < 5:
                    self.personality_traits["speaking_style"] = "brief and direct"
                else:
                    self.personality_traits["speaking_style"] = "clear and concise"
        except Exception as e:
            logger.error(f"Error updating personality: {str(e)}")

    def process_command(self, command: str) -> str:
        """Process the voice command and generate a response."""
        if not command:
            return ""
            
        logger.info(f"Processing command: {command}")
        self.conversation_history.append(("user", command))
        
        # Update personality based on conversation
        self._update_personality()
        
        # Check for matching response patterns
        response = None
        command_lower = command.lower().strip()
        
        # Remove wake word if present
        if Config.WAKE_WORD.lower() in command_lower:
            command_lower = command_lower.replace(Config.WAKE_WORD.lower(), "").strip()
            logger.info(f"Command after wake word removal: {command_lower}")
        
        # Store the interaction in memory if available
        if self.memory:
            # We'll store the response after generating it
            pass
            
        # Check for Google search command
        if "search" in command_lower and "google" in command_lower:
            # Extract the search query
            query = command_lower.replace("search", "").replace("google", "").replace("about", "").strip()
            if query:
                response = self._search_google(query)
                logger.info(f"Executing Google search for: {query}")
        
        # Check for learned commands in memory
        if not response and self.memory:
            try:
                action_type, action_data = self.memory.get_learned_command(command_lower)
                if action_type and action_data:
                    logger.info(f"Executing learned command: {action_type}")
                    response = self.execute_learned_command(action_type, action_data)
            except Exception as e:
                logger.error(f"Error executing learned command: {str(e)}")
        
        # If no search command, check for system commands
        if not response:
            # First check for exact matches in system commands
            for pattern, action in self.system_commands.items():
                if pattern == command_lower:
                    logger.info(f"Found exact match for system command: {pattern}")
                    try:
                        response = action()
                        break
                    except Exception as e:
                        logger.error(f"Error executing system command {pattern}: {str(e)}")
                        response = f"I had trouble with that command: {str(e)}"
                        break
            
            # If no exact match, check for partial matches
            if not response:
                for pattern, action in self.system_commands.items():
                    if pattern in command_lower:
                        logger.info(f"Found partial match for system command: {pattern}")
                        try:
                            response = action()
                            break
                        except Exception as e:
                            logger.error(f"Error executing system command {pattern}: {str(e)}")
                            response = f"I had trouble with that command: {str(e)}"
                            break
        
        # If no system command, check for regular responses
        if not response:
            # First check for exact matches
            for pattern, responses in self.responses.items():
                if pattern == command_lower:
                    logger.info(f"Found exact match for pattern: {pattern}")
                    try:
                        if callable(responses[0]):
                            response = random.choice(responses)()
                        else:
                            response = random.choice(responses)
                        break
                    except Exception as e:
                        logger.error(f"Error generating response for pattern {pattern}: {str(e)}")
                        response = random.choice(self.default_responses)
                        break
            
            # If no exact match, check for partial matches
            if not response:
                for pattern, responses in self.responses.items():
                    if pattern in command_lower:
                        logger.info(f"Found partial match for pattern: {pattern}")
                        try:
                            if callable(responses[0]):
                                response = random.choice(responses)()
                            else:
                                response = random.choice(responses)
                            break
                        except Exception as e:
                            logger.error(f"Error generating response for pattern {pattern}: {str(e)}")
                            response = random.choice(self.default_responses)
                            break
        
        # If still no match, use AI to generate a response
        if not response:
            logger.info("No matching command found, generating AI response")
            response = self._generate_ai_response(command)
        
        # Add response to conversation history
        self.conversation_history.append(("assistant", response))
        
        # Store in memory if available
        if self.memory:
            try:
                self.memory.store_interaction(command, response)
            except Exception as e:
                logger.error(f"Error storing interaction in memory: {str(e)}")
        
        # Keep conversation history manageable
        if len(self.conversation_history) > 10:
            self.conversation_history = self.conversation_history[-10:]
            
        return response
        
    def execute_learned_command(self, action_type, action_data):
        """Execute a command that was learned from previous interactions."""
        try:
            if action_type == "system_control":
                method_name = action_data.get("method")
                args = action_data.get("args", [])
                kwargs = action_data.get("kwargs", {})
                
                if hasattr(self.system_control, method_name):
                    method = getattr(self.system_control, method_name)
                    return method(*args, **kwargs)
            
            elif action_type == "web_search":
                method_name = action_data.get("method")
                args = action_data.get("args", [])
                kwargs = action_data.get("kwargs", {})
                
                if hasattr(self.web_search, method_name):
                    method = getattr(self.web_search, method_name)
                    return method(*args, **kwargs)
            
            elif action_type == "calendar":
                method_name = action_data.get("method")
                args = action_data.get("args", [])
                kwargs = action_data.get("kwargs", {})
                
                if hasattr(self.calendar, method_name):
                    method = getattr(self.calendar, method_name)
                    return method(*args, **kwargs)
            
            elif action_type == "email":
                method_name = action_data.get("method")
                args = action_data.get("args", [])
                kwargs = action_data.get("kwargs", {})
                
                if hasattr(self.email, method_name):
                    method = getattr(self.email, method_name)
                    return method(*args, **kwargs)
            
            elif action_type == "response":
                return action_data.get("text", "I've learned this response but something went wrong.")
            
            return "I couldn't execute that learned command."
        except Exception as e:
            logger.error(f"Error executing learned command: {str(e)}")
            return f"Error executing learned command: {str(e)}"
    
    def run(self):
        """Main loop for processing commands."""
        logger.info("Starting JARVIS brain")
        self.voice.start_listening()
        
        try:
            while True:
                command = self.voice.get_command()
                if command:
                    logger.info(f"Received command: {command}")
                    response = self.process_command(command)
                    logger.info(f"Command processed with response: {response}")
                time.sleep(0.05)  # Reduced delay for better responsiveness
        except KeyboardInterrupt:
            logger.info("Shutting down JARVIS")
            self.cleanup()
        except Exception as e:
            logger.error(f"Error in main loop: {str(e)}")
            self.cleanup()
    
    def set_memory(self, memory):
        """Set the memory system instance."""
        self.memory = memory
        logger.info("Memory system set in brain")
    
    def set_system_control(self, system_control):
        """Set the system control module instance."""
        self.system_control = system_control
        logger.info("System control module set in brain")
    
    def set_web_search(self, web_search):
        """Set the web search module instance."""
        self.web_search = web_search
        logger.info("Web search module set in brain")
    
    def set_calendar(self, calendar):
        """Set the calendar module instance."""
        self.calendar = calendar
        logger.info("Calendar module set in brain")
    
    def set_email(self, email):
        """Set the email module instance."""
        self.email = email
        logger.info("Email module set in brain")
    
    def cleanup(self):
        """Clean up resources before shutdown."""
        logger.info("Cleaning up resources...")
        
        # Clean up all modules
        if self.memory:
            self.memory.cleanup()
        
        if self.system_control:
            self.system_control.cleanup()
        
        if self.web_search:
            self.web_search.cleanup()
        
        if self.calendar:
            self.calendar.cleanup()
        
        if self.email:
            self.email.cleanup()
        
        self.voice.stop_listening()
        logger.info("JARVIS shutdown complete")