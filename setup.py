"""py2app build for the macOS menu bar app. Used by install.sh.

Building a real bundle (instead of a shell script that execs python) makes
macOS treat the process as "Agent Usage" rather than "Python", so it shows up
under System Settings > Menu Bar and runs natively as a background-only app.
"""
from setuptools import setup

setup(
    app=["agent_usage.py"],
    name="Agent Usage",
    data_files=["icon.png"],
    options={
        "py2app": {
            "plist": {
                "CFBundleName": "Agent Usage",
                "CFBundleDisplayName": "Agent Usage",
                "CFBundleIdentifier": "com.local.agentusage",
                "CFBundleShortVersionString": "1.0.0",
                "LSMinimumSystemVersion": "11.0",
                "LSUIElement": True,
            },
        }
    },
)
