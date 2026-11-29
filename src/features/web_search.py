import requests
import webbrowser
import urllib.parse
import wikipedia
import json
from datetime import datetime
from src.utils.logger import logger
from src.utils.config import Config

class WebSearch:
    def __init__(self):
        """Initialize the web search module."""
        self.weather_api_key = os.getenv('WEATHER_API_KEY')
        self.news_api_key = os.getenv('NEWS_API_KEY')
        self.weather_cache = {}
        self.weather_cache_duration = 1800  # 30 minutes
        self.last_weather_check = 0
        logger.info("Web search module initialized")
        
    def search_web(self, query):
        """Open a web browser with search results."""
        try:
            search_url = f"https://www.google.com/search?q={urllib.parse.quote(query)}"
            webbrowser.open(search_url)
            return f"I've opened a web search for '{query}'"
        except Exception as e:
            logger.error(f"Error searching web: {str(e)}")
            return f"I couldn't search the web: {str(e)}"
    
    def get_wikipedia_info(self, query, sentences=2):
        """Get information from Wikipedia."""
        try:
            # Search Wikipedia
            search_results = wikipedia.search(query)
            
            if not search_results:
                return f"I couldn't find any Wikipedia information about '{query}'"
            
            # Get the page for the first result
            try:
                page = wikipedia.page(search_results[0])
                # Get a summary of the page
                summary = wikipedia.summary(search_results[0], sentences=sentences)
                return f"According to Wikipedia: {summary}\n\nWould you like to know more?"
            except wikipedia.DisambiguationError as e:
                # Handle disambiguation pages
                return f"There are multiple Wikipedia entries for '{query}'. Did you mean: {', '.join(e.options[:5])}?"
        except Exception as e:
            logger.error(f"Error getting Wikipedia info: {str(e)}")
            return f"I couldn't retrieve Wikipedia information: {str(e)}"
    
    def get_weather(self, location):
        """Get current weather information for a location."""
        if not self.weather_api_key:
            return "Weather API key is not configured. Please set the WEATHER_API_KEY environment variable."
        
        try:
            current_time = time.time()
            cache_key = location.lower()
            
            # Check if we have cached data that's still valid
            if cache_key in self.weather_cache and \
               current_time - self.last_weather_check < self.weather_cache_duration:
                weather_data = self.weather_cache[cache_key]
                return self._format_weather_response(weather_data, location)
            
            # Make API request
            url = f"http://api.openweathermap.org/data/2.5/weather?q={urllib.parse.quote(location)}&appid={self.weather_api_key}&units=metric"
            response = requests.get(url)
            response.raise_for_status()
            
            weather_data = response.json()
            
            # Update cache
            self.weather_cache[cache_key] = weather_data
            self.last_weather_check = current_time
            
            return self._format_weather_response(weather_data, location)
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                return f"I couldn't find weather information for '{location}'. Please check the location name."
            else:
                logger.error(f"Weather API HTTP error: {str(e)}")
                return f"I couldn't retrieve weather information: {str(e)}"
        except Exception as e:
            logger.error(f"Error getting weather: {str(e)}")
            return f"I couldn't retrieve weather information: {str(e)}"
    
    def _format_weather_response(self, weather_data, location):
        """Format weather data into a readable response."""
        try:
            main = weather_data.get('main', {})
            weather = weather_data.get('weather', [{}])[0]
            wind = weather_data.get('wind', {})
            
            temp = main.get('temp')
            feels_like = main.get('feels_like')
            humidity = main.get('humidity')
            description = weather.get('description')
            wind_speed = wind.get('speed')
            
            response = f"Current weather in {location}:\n"
            response += f"Temperature: {temp}°C (feels like {feels_like}°C)\n"
            response += f"Conditions: {description.capitalize()}\n"
            response += f"Humidity: {humidity}%\n"
            response += f"Wind Speed: {wind_speed} m/s"
            
            return response
        except Exception as e:
            logger.error(f"Error formatting weather response: {str(e)}")
            return f"I retrieved weather data but couldn't format it properly: {str(e)}"
    
    def get_news(self, category='general', count=5):
        """Get latest news headlines."""
        if not self.news_api_key:
            return "News API key is not configured. Please set the NEWS_API_KEY environment variable."
        
        try:
            from newsapi import NewsApiClient
            newsapi = NewsApiClient(api_key=self.news_api_key)
            
            # Get top headlines
            top_headlines = newsapi.get_top_headlines(
                category=category,
                language='en',
                country='us'
            )
            
            articles = top_headlines.get('articles', [])
            
            if not articles:
                return f"I couldn't find any news in the '{category}' category."
            
            # Format the response
            response = f"Here are the latest {category} news headlines:\n\n"
            
            for i, article in enumerate(articles[:count], 1):
                title = article.get('title')
                source = article.get('source', {}).get('name')
                response += f"{i}. {title} ({source})\n"
            
            return response
        except Exception as e:
            logger.error(f"Error getting news: {str(e)}")
            return f"I couldn't retrieve news information: {str(e)}"
    
    def open_website(self, website):
        """Open a specific website."""
        try:
            # Add http:// prefix if not present
            if not website.startswith(('http://', 'https://')):
                website = 'https://' + website
            
            webbrowser.open(website)
            return f"I've opened {website}"
        except Exception as e:
            logger.error(f"Error opening website: {str(e)}")
            return f"I couldn't open the website: {str(e)}"
    
    def cleanup(self):
        """Perform any necessary cleanup operations."""
        logger.info("Web search module cleanup complete")

# Add missing import at the top
import os
import time