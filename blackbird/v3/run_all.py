#!/usr/bin/env python3
"""Orchestrator: Start all BlackBird v3 processes (Supervisor + Cores + Dashboard)."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional


class ProcessManager:
    """Process manager for BlackBird v3."""
    
    def __init__(self, mode: str = "distributed", dashboard: bool = True):
        self.mode = mode
        self.dashboard = dashboard
        self.processes: Dict[str, subprocess.Popen] = {}
        self.project_root = Path(__file__).parent
        self.python = sys.executable
    
    def start_process(self, name: str, script: str, args: List[str] = None) -> bool:
        """Start a process."""
        args = args or []
        cmd = [self.python, "-m", script] + args
        
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=self.project_root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=1,
                universal_newlines=True,
            )
            self.processes[name] = proc
            print(f"[Orchestrator] Started {name} (PID: {proc.pid})")
            return True
        except Exception as e:
            print(f"[Orchestrator] Failed to start {name}: {e}")
            return False
    
    def start_all(self) -> bool:
        """Start all processes."""
        print(f"[Orchestrator] Starting BlackBird v3 in {self.mode} mode...")
        
        # 1. Supervisor (starts cores internally in distributed mode)
        if self.mode == "distributed":
            if not self.start_process("supervisor", "blackbird.v3.cores.supervisor", [self.mode]):
                return False
            # Give supervisor time to start cores
            time.sleep(5)
        else:
            # Standalone: start each core directly
            for core in ["alpha", "beta", "gamma"]:
                if not self.start_process(core, f"blackbird.v3.cores.core_{core}", [self.mode]):
                    return False
                time.sleep(1)
        
        # 2. Dashboard (API Gateway)
        if self.dashboard:
            if not self.start_process("dashboard", "blackbird.server", ["serve"]):
                return False
        
        return True
    
    def monitor(self) -> None:
        """Monitor process output."""
        def read_output(name: str, proc: subprocess.Popen) -> None:
            while True:
                line = proc.stdout.readline()
                if not line:
                    break
                print(f"[{name}] {line.rstrip()}")
        
        import threading
        threads = []
        for name, proc in self.processes.items():
            t = threading.Thread(target=read_output, args=(name, proc), daemon=True)
            t.start()
            threads.append(t)
        
        # Wait for all processes
        for name, proc in self.processes.items():
            try:
                proc.wait()
                print(f"[Orchestrator] {name} exited with code {proc.returncode}")
            except KeyboardInterrupt:
                break
        
        # If any process dies, terminate all
        self.terminate_all()
    
    def terminate_all(self) -> None:
        """Terminate all processes."""
        print("[Orchestrator] Terminating all processes...")
        for name, proc in self.processes.items():
            if proc.poll() is None:
                print(f"[Orchestrator] Terminating {name}...")
                proc.terminate()
        
        # Wait with timeout
        for name, proc in self.processes.items():
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                print(f"[Orchestrator] Killing {name}...")
                proc.kill()
                proc.wait()
        
        print("[Orchestrator] All processes terminated")


def main():
    parser = argparse.ArgumentParser(description="BlackBird v3 Orchestrator")
    parser.add_argument("--mode", choices=["distributed", "standalone"], default="distributed",
                       help="Deployment mode")
    parser.add_argument("--no-dashboard", action="store_true", help="Disable dashboard")
    parser.add_argument("--core", choices=["alpha", "beta", "gamma", "supervisor"], 
                       help="Start only a specific core")
    args = parser.parse_args()
    
    # Set environment
    os.environ.setdefault("BLACKBIRD_MODE", "paper")
    os.environ.setdefault("BLACKBIRD_FEED", "auto")
    os.environ.setdefault("BLACKBIRD_BROKER", "auto")
    
    manager = ProcessManager(mode=args.mode, dashboard=not args.no_dashboard)
    
    # Handle signals
    def signal_handler(sig, frame):
        print("\n[Orchestrator] Received signal, shutting down...")
        manager.terminate_all()
        sys.exit(0)
    
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    if args.core:
        # Start single core
        mode = args.mode
        if args.core == "supervisor" and mode == "distributed":
            manager.start_process("supervisor", "blackbird.v3.cores.supervisor", [mode])
        else:
            manager.start_process(args.core, f"blackbird.v3.cores.core_{args.core}", [mode])
    else:
        # Start all
        if not manager.start_all():
            print("[Orchestrator] Failed to start all processes")
            sys.exit(1)
    
    try:
        manager.monitor()
    except KeyboardInterrupt:
        pass
    finally:
        manager.terminate_all()


if __name__ == "__main__":
    main()