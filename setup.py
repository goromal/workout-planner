from setuptools import setup, find_packages

setup(
    name="workout-planner",
    version="0.0.1",
    packages=find_packages(exclude=["tests"]),
    package_data={"workout_planner": ["default_volume.yaml"]},
    install_requires=[
        "click",
        "pyyaml",
        "easy-google-auth",
        "grpcio",
    ],
    entry_points={
        "console_scripts": [
            "workout-planner=workout_planner.cli:main",
        ],
    },
)
