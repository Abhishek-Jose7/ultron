import os
import smtplib
import imaplib
import email
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime
from src.utils.logger import logger
from src.utils.config import Config

class EmailClient:
    def __init__(self):
        """Initialize the email client module."""
        self.smtp_server = os.getenv('SMTP_SERVER')
        self.smtp_port = int(os.getenv('SMTP_PORT', '587'))
        self.imap_server = os.getenv('IMAP_SERVER')
        self.imap_port = int(os.getenv('IMAP_PORT', '993'))
        self.email_address = os.getenv('EMAIL_ADDRESS')
        self.email_password = os.getenv('EMAIL_PASSWORD')
        self.is_configured = self._check_configuration()
        logger.info(f"Email client module initialized. Configured: {self.is_configured}")
    
    def _check_configuration(self):
        """Check if email is properly configured."""
        required_vars = ['SMTP_SERVER', 'EMAIL_ADDRESS', 'EMAIL_PASSWORD']
        for var in required_vars:
            if not os.getenv(var):
                logger.warning(f"Email configuration missing: {var}")
                return False
        return True
    
    def send_email(self, recipient, subject, body):
        """Send an email to the specified recipient."""
        if not self.is_configured:
            return "Email is not configured. Please set the required environment variables."
        
        try:
            # Create message
            msg = MIMEMultipart()
            msg['From'] = self.email_address
            msg['To'] = recipient
            msg['Subject'] = subject
            
            # Attach body
            msg.attach(MIMEText(body, 'plain'))
            
            # Connect to server and send
            with smtplib.SMTP(self.smtp_server, self.smtp_port) as server:
                server.starttls()  # Secure the connection
                server.login(self.email_address, self.email_password)
                server.send_message(msg)
            
            logger.info(f"Email sent to {recipient}")
            return f"Email sent to {recipient} with subject '{subject}'"
        
        except Exception as e:
            logger.error(f"Error sending email: {str(e)}")
            return f"Failed to send email: {str(e)}"
    
    def check_inbox(self, limit=5, unread_only=True):
        """Check inbox for new emails."""
        if not self.is_configured or not self.imap_server:
            return "Email inbox checking is not configured. Please set the required environment variables."
        
        try:
            # Connect to the server
            mail = imaplib.IMAP4_SSL(self.imap_server, self.imap_port)
            mail.login(self.email_address, self.email_password)
            mail.select('inbox')
            
            # Search for emails
            search_criteria = '(UNSEEN)' if unread_only else 'ALL'
            status, data = mail.search(None, search_criteria)
            
            if status != 'OK':
                return "Failed to search for emails"
            
            # Get email IDs
            email_ids = data[0].split()
            
            if not email_ids:
                return "No new emails" if unread_only else "No emails found"
            
            # Process emails
            emails = []
            for e_id in email_ids[-limit:]:
                status, data = mail.fetch(e_id, '(RFC822)')
                
                if status != 'OK':
                    continue
                
                raw_email = data[0][1]
                msg = email.message_from_bytes(raw_email)
                
                # Extract information
                from_addr = email.utils.parseaddr(msg['From'])[1]
                subject = msg['Subject']
                date = msg['Date']
                
                # Get body
                body = ""
                if msg.is_multipart():
                    for part in msg.walk():
                        content_type = part.get_content_type()
                        content_disposition = str(part.get('Content-Disposition'))
                        
                        if content_type == 'text/plain' and 'attachment' not in content_disposition:
                            body = part.get_payload(decode=True).decode()
                            break
                else:
                    body = msg.get_payload(decode=True).decode()
                
                # Truncate body if too long
                if len(body) > 100:
                    body = body[:100] + "..."
                
                emails.append({
                    'from': from_addr,
                    'subject': subject,
                    'date': date,
                    'body': body
                })
            
            # Format response
            if not emails:
                return "No new emails" if unread_only else "No emails found"
            
            response = f"{'New' if unread_only else 'Recent'} emails ({len(emails)}):\n\n"
            
            for i, email_data in enumerate(emails, 1):
                response += f"{i}. From: {email_data['from']}\n"
                response += f"   Subject: {email_data['subject']}\n"
                response += f"   Date: {email_data['date']}\n"
                response += f"   Preview: {email_data['body']}\n\n"
            
            mail.close()
            mail.logout()
            
            return response
        
        except Exception as e:
            logger.error(f"Error checking inbox: {str(e)}")
            return f"Failed to check inbox: {str(e)}"
    
    def send_quick_email(self, recipient_name, subject, body):
        """Send an email to a predefined contact by name."""
        if not self.is_configured:
            return "Email is not configured. Please set the required environment variables."
        
        # This would normally look up contacts from a database or file
        # For now, we'll use a simple dictionary
        contacts = {
            "john": "john.doe@example.com",
            "jane": "jane.doe@example.com",
            "boss": "boss@company.com",
            "work": "work@company.com"
        }
        
        recipient_name = recipient_name.lower()
        
        if recipient_name not in contacts:
            return f"Contact '{recipient_name}' not found in your contacts"
        
        recipient_email = contacts[recipient_name]
        return self.send_email(recipient_email, subject, body)
    
    def cleanup(self):
        """Perform any necessary cleanup operations."""
        logger.info("Email client module cleanup complete")