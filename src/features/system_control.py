import os
import subprocess
import psutil
import pyautogui
import time
from datetime import datetime
from src.utils.logger import logger
from src.utils.config import Config

class SystemControl:
    def __init__(self):
        """Initialize the system control module."""
        logger.info("System control module initialized")
        self.volume_control = None
        try:
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
            from comtypes import CLSCTX_ALL
            self.volume_control = True
            logger.info("Volume control initialized successfully")
        except Exception as e:
            logger.warning(f"Volume control initialization failed: {str(e)}")
            self.volume_control = False

    def get_system_info(self):
        """Get system information."""
        try:
            cpu_percent = psutil.cpu_percent(interval=1)
            memory = psutil.virtual_memory()
            memory_percent = memory.percent
            disk = psutil.disk_usage('/')
            disk_percent = disk.percent
            battery = psutil.sensors_battery()
            battery_percent = battery.percent if battery else "N/A"
            power_plugged = "Yes" if battery and battery.power_plugged else "No"
            
            info = {
                "cpu_usage": f"{cpu_percent}%",
                "memory_usage": f"{memory_percent}%",
                "disk_usage": f"{disk_percent}%",
                "battery": f"{battery_percent}%" if battery_percent != "N/A" else "N/A",
                "power_plugged": power_plugged,
                "boot_time": datetime.fromtimestamp(psutil.boot_time()).strftime("%Y-%m-%d %H:%M:%S")
            }
            
            return info
        except Exception as e:
            logger.error(f"Error getting system info: {str(e)}")
            return {"error": str(e)}

    def set_volume(self, level):
        """Set system volume level (0-100)."""
        if not self.volume_control:
            return "Volume control is not available"
            
        try:
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
            from comtypes import CLSCTX_ALL
            from ctypes import cast, POINTER
            
            # Ensure level is between 0 and 100
            level = max(0, min(100, level))
            
            # Convert to 0-1 range
            volume_level = level / 100.0
            
            devices = AudioUtilities.GetSpeakers()
            interface = devices.Activate(
                IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            volume = cast(interface, POINTER(IAudioEndpointVolume))
            volume.SetMasterVolumeLevelScalar(volume_level, None)
            
            return f"Volume set to {level}%"
        except Exception as e:
            logger.error(f"Error setting volume: {str(e)}")
            return f"Failed to set volume: {str(e)}"

    def mute_volume(self, mute=True):
        """Mute or unmute system volume."""
        if not self.volume_control:
            return "Volume control is not available"
            
        try:
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
            from comtypes import CLSCTX_ALL
            from ctypes import cast, POINTER
            
            devices = AudioUtilities.GetSpeakers()
            interface = devices.Activate(
                IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            volume = cast(interface, POINTER(IAudioEndpointVolume))
            volume.SetMute(mute, None)
            
            return "Volume muted" if mute else "Volume unmuted"
        except Exception as e:
            logger.error(f"Error {'muting' if mute else 'unmuting'} volume: {str(e)}")
            return f"Failed to {'mute' if mute else 'unmute'} volume: {str(e)}"

    def open_application(self, app_name):
        """Open an application by name."""
        try:
            # Common applications dictionary with their paths
            common_apps = {
                "notepad": "notepad.exe",
                "calculator": "calc.exe",
                "file explorer": "explorer.exe",
                "browser": "msedge.exe",  # Default to Edge, can be customized
                "word": "WINWORD.EXE",
                "excel": "EXCEL.EXE",
                "powerpoint": "POWERPNT.EXE",
                "cmd": "cmd.exe",
                "powershell": "powershell.exe",
                "paint": "mspaint.exe",
                "control panel": "control.exe"
            }
            
            # Normalize app name
            app_name_lower = app_name.lower()
            
            # Check if it's a common app
            if app_name_lower in common_apps:
                subprocess.Popen(common_apps[app_name_lower])
                return f"Opening {app_name}"
            
            # Try to open as a direct command
            subprocess.Popen(app_name)
            return f"Attempting to open {app_name}"
        except Exception as e:
            logger.error(f"Error opening application {app_name}: {str(e)}")
            return f"Failed to open {app_name}: {str(e)}"

    def close_application(self, app_name):
        """Close an application by name."""
        try:
            app_name_lower = app_name.lower()
            closed = False
            
            for proc in psutil.process_iter(['pid', 'name']):
                try:
                    process_name = proc.info['name'].lower()
                    if app_name_lower in process_name:
                        psutil.Process(proc.info['pid']).terminate()
                        closed = True
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    pass
            
            if closed:
                return f"Closed {app_name}"
            else:
                return f"Could not find {app_name} running"
        except Exception as e:
            logger.error(f"Error closing application {app_name}: {str(e)}")
            return f"Failed to close {app_name}: {str(e)}"

    def take_screenshot(self, filename=None):
        """Take a screenshot and save it."""
        try:
            if not filename:
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                filename = os.path.join(Config.DATA_DIR, f"screenshot_{timestamp}.png")
            
            screenshot = pyautogui.screenshot()
            screenshot.save(filename)
            
            return f"Screenshot saved to {filename}"
        except Exception as e:
            logger.error(f"Error taking screenshot: {str(e)}")
            return f"Failed to take screenshot: {str(e)}"

    def shutdown_system(self, delay=60):
        """Shutdown the system after a delay (in seconds)."""
        try:
            # Use shutdown command with a delay
            subprocess.run(["shutdown", "/s", "/t", str(delay)])
            return f"System will shutdown in {delay} seconds. Say 'cancel shutdown' to abort."
        except Exception as e:
            logger.error(f"Error initiating shutdown: {str(e)}")
            return f"Failed to initiate shutdown: {str(e)}"

    def restart_system(self, delay=60):
        """Restart the system after a delay (in seconds)."""
        try:
            # Use shutdown command with restart flag
            subprocess.run(["shutdown", "/r", "/t", str(delay)])
            return f"System will restart in {delay} seconds. Say 'cancel restart' to abort."
        except Exception as e:
            logger.error(f"Error initiating restart: {str(e)}")
            return f"Failed to initiate restart: {str(e)}"

    def cancel_shutdown(self):
        """Cancel a scheduled shutdown or restart."""
        try:
            subprocess.run(["shutdown", "/a"])
            return "Scheduled shutdown or restart has been cancelled"
        except Exception as e:
            logger.error(f"Error cancelling shutdown: {str(e)}")
            return f"Failed to cancel shutdown: {str(e)}"

    def lock_system(self):
        """Lock the system."""
        try:
            subprocess.run(["rundll32.exe", "user32.dll,LockWorkStation"])
            return "System locked"
        except Exception as e:
            logger.error(f"Error locking system: {str(e)}")
            return f"Failed to lock system: {str(e)}"

    def sleep_system(self):
        """Put the system to sleep."""
        try:
            subprocess.run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
            return "Putting system to sleep"
        except Exception as e:
            logger.error(f"Error putting system to sleep: {str(e)}")
            return f"Failed to put system to sleep: {str(e)}"

    def cleanup(self):
        """Perform any necessary cleanup operations."""
        logger.info("System control module cleanup complete")