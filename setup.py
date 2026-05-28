from setuptools import setup, find_packages

setup(
    name="offline_sc",
    version="0.1.0",
    packages=find_packages(),
    python_requires=">=3.8",
    install_requires=[
        "obspy>=1.3",
        "PyQt5>=5.12",
        "matplotlib>=3.5",
        "numpy>=1.21",
    ],
    entry_points={},
)
