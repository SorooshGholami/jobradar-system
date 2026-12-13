"""JobRadar, the Windows program: the panel in a window of its own and a radar by the clock
that shows how the runs go.

    %USERPROFILE%\\.jobradar-desktop\\venv\\Scripts\\pythonw.exe -m jobradar_desktop [--hidden | --quit]

It runs on Windows (Python 3.14, pywebview with WebView2, pystray), from the copy that
``windows/desktop-app.ps1 -Install`` puts in ``%USERPROFILE%\\.jobradar-desktop\\app``, so it
starts even when WSL does not answer. It only shows: the window loads the panel from
http://127.0.0.1:8765/ (served from WSL), and the icon reads the panel's ``/api/status``.
Closing the window or quitting the program leaves the panel, its runs and the observer
running. A second start hands its request to the running one (``channel``) and ends.
"""
