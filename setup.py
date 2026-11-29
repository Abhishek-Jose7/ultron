from setuptools import setup, find_packages

setup(
    name="jarvis",
    version="0.1",
    packages=find_packages(),
    install_requires=[
        'SpeechRecognition',
        'pyttsx3',
        'python-dotenv',
        'transformers',
        'torch',
        'accelerate',
        'sentencepiece',
    ],
) 