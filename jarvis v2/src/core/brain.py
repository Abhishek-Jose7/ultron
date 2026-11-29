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

class Brain:
    def __init__(self, voice_assistant: VoiceAssistant):
        self.voice = voice_assistant
        self.conversation_history = []
        self.last_weather_check = 0
        self.weather_cache = {}
        self.weather_cache_duration = 1800  # 30 minutes
        
        # Initialize response patterns
        self.responses = {
            "hello": [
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
            "what date": [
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
            "open camera": lambda: self._open_application("start microsoft.windows.camera:", "Opening Camera"),
            "open photos": lambda: self._open_application("ms-photos:", "Opening Photos app"),
            "open store": lambda: self._open_application("ms-windows-store:", "Opening Microsoft Store"),
            "open mail": lambda: self._open_application("outlookmail:", "Opening Mail app"),
            "open calendar": lambda: self._open_application("outlookcal:", "Opening Calendar"),
            "open maps": lambda: self._open_application("bingmaps:", "Opening Maps"),
            "open weather": lambda: self._open_application("bingweather:", "Opening Weather app"),
            "open news": lambda: self._open_application("msnnews:", "Opening News app"),
            "open sports": lambda: self._open_application("msnsports:", "Opening Sports app"),
            "open money": lambda: self._open_application("msnmoney:", "Opening Money app"),
            "open movies": lambda: self._open_application("msnmovies:", "Opening Movies app"),
            "open music": lambda: self._open_application("msnmusic:", "Opening Music app"),
            "open games": lambda: self._open_application("msngames:", "Opening Games app"),
            "open edge": lambda: self._open_application("msedge", "Launching Microsoft Edge"),
            "open firefox": lambda: self._open_application("firefox", "Launching Firefox"),
            "open opera": lambda: self._open_application("opera", "Launching Opera"),
            "open brave": lambda: self._open_application("brave", "Launching Brave browser"),
            "open vscode": lambda: self._open_application("code", "Opening Visual Studio Code"),
            "open visual studio": lambda: self._open_application("devenv", "Launching Visual Studio"),
            "open visual studio code": lambda: self._open_application("code", "Opening Visual Studio Code"),
            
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
            "clipboard": lambda: self._get_clipboard(),
            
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
            "open maps": lambda: self._open_website("https://maps.google.com", "Opening Google Maps"),
            "open earth": lambda: self._open_website("https://earth.google.com", "Opening Google Earth"),
            "open news": lambda: self._open_website("https://news.google.com", "Opening Google News"),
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
            "open youtube kids": lambda: self._open_website("https://kids.youtube.com", "Opening YouTube Kids"),
            "open youtube gaming": lambda: self._open_website("https://gaming.youtube.com", "Opening YouTube Gaming"),
            "open youtube vr": lambda: self._open_website("https://vr.youtube.com", "Opening YouTube VR"),
            "open youtube creator": lambda: self._open_website("https://creator.youtube.com", "Opening YouTube Creator Studio"),
            "open youtube artist": lambda: self._open_website("https://artist.youtube.com", "Opening YouTube Artist"),
            "open youtube brand": lambda: self._open_website("https://brand.youtube.com", "Opening YouTube Brand"),
            "open youtube ads": lambda: self._open_website("https://ads.youtube.com", "Opening YouTube Ads"),
            "open youtube analytics": lambda: self._open_website("https://analytics.youtube.com", "Opening YouTube Analytics")
        }
        
        # Default responses for unrecognized commands
        self.default_responses = [
            "I'm not sure I understand. Could you please rephrase that?",
            "I didn't quite catch that. Could you say it differently?",
            "I'm still learning. Could you try asking in a different way?",
            "I'm not sure how to help with that yet. Is there something else I can do?"
        ]
        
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
                        subprocess.Popen(expanded_path)
                        return message
                
                # If Chrome not found in standard locations, try to open it directly
                subprocess.Popen("chrome")
                return message
            else:
                subprocess.Popen(app_name)
                return message
        except Exception as e:
            logger.error(f"Error opening application {app_name}: {str(e)}")
            return f"Sorry, I couldn't open {app_name}"
    
    def _open_website(self, url: str, message: str) -> str:
        """Open a website in the default browser."""
        try:
            webbrowser.open(url)
            return message
        except Exception as e:
            logger.error(f"Error opening website {url}: {str(e)}")
            return f"Sorry, I couldn't open that website"
    
    def _search_google(self, query: str) -> str:
        """Search Google for the given query."""
        try:
            search_url = f"https://www.google.com/search?q={urllib.parse.quote(query)}"
            webbrowser.open(search_url)
            return f"Searching Google for '{query}'"
        except Exception as e:
            logger.error(f"Error searching Google: {str(e)}")
            return "Sorry, I couldn't perform that search"
    
    def process_command(self, command: str) -> str:
        """Process the voice command and generate a response."""
        if not command:
            return
            
        logger.info(f"Processing command: {command}")
        self.conversation_history.append(("user", command))
        
        # Check for matching response patterns
        response = None
        command_lower = command.lower()
        
        # Check for Google search command
        if "search" in command_lower and "google" in command_lower:
            # Extract the search query
            query = command_lower.replace("search", "").replace("google", "").replace("about", "").strip()
            if query:
                response = self._search_google(query)
        
        # If no search command, check for system commands
        if not response:
            for pattern, action in self.system_commands.items():
                if pattern in command_lower:
                    response = action()
                    break
        
        # If no system command, check for regular responses
        if not response:
            # First check for exact matches
            for pattern, responses in self.responses.items():
                if pattern == command_lower:
                    if callable(responses[0]):
                        response = random.choice(responses)()
                    else:
                        response = random.choice(responses)
                    break
            
            # If no exact match, check for partial matches
            if not response:
                for pattern, responses in self.responses.items():
                    if pattern in command_lower:
                        if callable(responses[0]):
                            response = random.choice(responses)()
                        else:
                            response = random.choice(responses)
                        break
        
        # If still no match, use a default response
        if not response:
            response = random.choice(self.default_responses)
        
        # Add response to conversation history
        self.conversation_history.append(("assistant", response))
        
        # Speak the response
        self.voice.speak(response)
        
        # Keep conversation history manageable
        if len(self.conversation_history) > 10:
            self.conversation_history = self.conversation_history[-10:]
    
    def run(self):
        """Main loop for processing commands."""
        logger.info("Starting JARVIS brain")
        self.voice.start_listening()
        
        try:
            while True:
                command = self.voice.get_command()
                if command:
                    self.process_command(command)
                time.sleep(0.05)  # Reduced delay for better responsiveness
        except KeyboardInterrupt:
            logger.info("Shutting down JARVIS")
            self.cleanup()
    
    def cleanup(self):
        """Clean up resources before shutdown."""
        self.voice.stop_listening()
        logger.info("JARVIS shutdown complete") 