import os
import datetime
import json
from src.utils.logger import logger
from src.utils.config import Config
from src.core.memory import Memory

class Calendar:
    def __init__(self):
        """Initialize the calendar module."""
        self.memory = Memory()
        self.calendar_file = os.path.join(Config.DATA_DIR, 'calendar_events.json')
        self._load_events()
        logger.info("Calendar module initialized")
    
    def _load_events(self):
        """Load calendar events from file."""
        try:
            if os.path.exists(self.calendar_file):
                with open(self.calendar_file, 'r') as f:
                    self.events = json.load(f)
            else:
                self.events = []
                self._save_events()
        except Exception as e:
            logger.error(f"Error loading calendar events: {str(e)}")
            self.events = []
    
    def _save_events(self):
        """Save calendar events to file."""
        try:
            with open(self.calendar_file, 'w') as f:
                json.dump(self.events, f, indent=2)
        except Exception as e:
            logger.error(f"Error saving calendar events: {str(e)}")
    
    def add_event(self, title, date_str, time_str=None, description=None):
        """Add a new calendar event."""
        try:
            # Parse date string (expected format: YYYY-MM-DD)
            try:
                event_date = datetime.datetime.strptime(date_str, "%Y-%m-%d").date()
            except ValueError:
                # Try alternative format (MM/DD/YYYY)
                event_date = datetime.datetime.strptime(date_str, "%m/%d/%Y").date()
            
            # Parse time if provided (expected format: HH:MM)
            event_time = None
            if time_str:
                try:
                    time_obj = datetime.datetime.strptime(time_str, "%H:%M").time()
                    event_time = time_obj.strftime("%H:%M")
                except ValueError:
                    # Try alternative format (h:MM AM/PM)
                    time_obj = datetime.datetime.strptime(time_str, "%I:%M %p").time()
                    event_time = time_obj.strftime("%H:%M")
            
            # Create event object
            event = {
                "id": len(self.events) + 1,
                "title": title,
                "date": event_date.strftime("%Y-%m-%d"),
                "time": event_time,
                "description": description,
                "created_at": datetime.datetime.now().isoformat()
            }
            
            # Add to events list
            self.events.append(event)
            self._save_events()
            
            # Also add as a reminder in memory
            due_date = f"{event['date']}T{event['time']}:00" if event['time'] else f"{event['date']}T00:00:00"
            self.memory.add_reminder(title, description or "", due_date)
            
            return f"Event '{title}' added to calendar for {event_date.strftime('%A, %B %d, %Y')}{' at ' + event_time if event_time else ''}"
        except Exception as e:
            logger.error(f"Error adding calendar event: {str(e)}")
            return f"I couldn't add the event to the calendar: {str(e)}"
    
    def get_events(self, date_str=None):
        """Get calendar events for a specific date or upcoming events."""
        try:
            if date_str:
                # Parse date string
                try:
                    target_date = datetime.datetime.strptime(date_str, "%Y-%m-%d").date()
                except ValueError:
                    # Try alternative format
                    target_date = datetime.datetime.strptime(date_str, "%m/%d/%Y").date()
                
                # Filter events for the target date
                date_events = [e for e in self.events if e["date"] == target_date.strftime("%Y-%m-%d")]
                
                if not date_events:
                    return f"No events scheduled for {target_date.strftime('%A, %B %d, %Y')}"
                
                response = f"Events for {target_date.strftime('%A, %B %d, %Y')}:\n"
                for event in date_events:
                    time_str = f" at {event['time']}" if event.get('time') else ""
                    desc_str = f": {event['description']}" if event.get('description') else ""
                    response += f"- {event['title']}{time_str}{desc_str}\n"
                
                return response
            else:
                # Get today's date
                today = datetime.date.today()
                
                # Filter upcoming events (today and future)
                upcoming_events = [e for e in self.events if datetime.datetime.strptime(e["date"], "%Y-%m-%d").date() >= today]
                
                # Sort by date
                upcoming_events.sort(key=lambda e: e["date"])
                
                if not upcoming_events:
                    return "No upcoming events scheduled"
                
                response = "Upcoming events:\n"
                current_date = None
                
                for event in upcoming_events[:10]:  # Limit to 10 events
                    event_date = datetime.datetime.strptime(event["date"], "%Y-%m-%d").date()
                    
                    # Add date header if it's a new date
                    if current_date != event_date:
                        current_date = event_date
                        response += f"\n{event_date.strftime('%A, %B %d, %Y')}:\n"
                    
                    time_str = f" at {event['time']}" if event.get('time') else ""
                    desc_str = f": {event['description']}" if event.get('description') else ""
                    response += f"- {event['title']}{time_str}{desc_str}\n"
                
                return response
        except Exception as e:
            logger.error(f"Error getting calendar events: {str(e)}")
            return f"I couldn't retrieve the calendar events: {str(e)}"
    
    def remove_event(self, event_id=None, title=None, date_str=None):
        """Remove a calendar event by ID, title, or date."""
        try:
            if event_id is not None:
                # Remove by ID
                event_id = int(event_id)
                for i, event in enumerate(self.events):
                    if event["id"] == event_id:
                        removed_event = self.events.pop(i)
                        self._save_events()
                        return f"Event '{removed_event['title']}' has been removed from the calendar"
                return f"No event found with ID {event_id}"
            
            elif title and date_str:
                # Remove by title and date
                try:
                    target_date = datetime.datetime.strptime(date_str, "%Y-%m-%d").date()
                except ValueError:
                    # Try alternative format
                    target_date = datetime.datetime.strptime(date_str, "%m/%d/%Y").date()
                
                date_str_normalized = target_date.strftime("%Y-%m-%d")
                
                for i, event in enumerate(self.events):
                    if event["title"].lower() == title.lower() and event["date"] == date_str_normalized:
                        removed_event = self.events.pop(i)
                        self._save_events()
                        return f"Event '{removed_event['title']}' on {target_date.strftime('%A, %B %d, %Y')} has been removed from the calendar"
                
                return f"No event found with title '{title}' on {target_date.strftime('%A, %B %d, %Y')}"
            
            elif title:
                # Remove by title (first match)
                for i, event in enumerate(self.events):
                    if event["title"].lower() == title.lower():
                        removed_event = self.events.pop(i)
                        self._save_events()
                        return f"Event '{removed_event['title']}' has been removed from the calendar"
                
                return f"No event found with title '{title}'"
            
            else:
                return "Please specify an event ID, title, or date to remove an event"
        
        except Exception as e:
            logger.error(f"Error removing calendar event: {str(e)}")
            return f"I couldn't remove the event from the calendar: {str(e)}"
    
    def get_today_events(self):
        """Get events scheduled for today."""
        today = datetime.date.today().strftime("%Y-%m-%d")
        return self.get_events(today)
    
    def cleanup(self):
        """Perform any necessary cleanup operations."""
        self._save_events()
        logger.info("Calendar module cleanup complete")