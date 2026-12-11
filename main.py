import argparse
import os
import sys

# Ensure local imports work correctly
sys.path.append(os.path.dirname(__file__))


def run_gui() -> None:
    """
    Launch the desktop PyWebView application window.

    :return: None
    """
    from ui.desktop import run_desktop_app
    run_desktop_app()


def run_cli(args: argparse.Namespace) -> None:
    """
    Execute training log generation from terminal CLI arguments.

    :param args: Parsed command-line arguments namespace.
    :return: None
    """
    from datetime import datetime
    from core.config import get_config
    from core.session_loader import load_session_chain
    from core.xlsx_generator import TrainingLogProcessor

    config = get_config(reconfigure=args.reconfigure, cli_mode=True)
    sessions_dir = config.get("sessions_dir", "")
    output_dir = config.get("output_dir", "")

    try:
        chain = load_session_chain(sessions_dir)
    except Exception as e:
        print(f"CRITICAL ERROR: Could not load 'sessions.py' from {sessions_dir}: {e}")
        sys.exit(1)

    timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    filename = os.path.join(output_dir, f"Training_Log_{timestamp}.xlsx")

    user_profile = {
        "name": chain.owner,
        "sex": chain.sex,
    }
    app = TrainingLogProcessor(
        filename,
        chain.merged_exercise_registry,
        chain.merged_user_data,
        chain.merged_bodymass_log,
        user_profile=user_profile,
        source_files=chain.ordered_files,
        plot_scope="Full Linked History",
    )
    try:
        app.validate_data()
        app.write_headers()
        app.process_data(chain.merged_user_data)
        app.write_calculations()
        app.generate_charts()
        app.write_definitions()
        app.write_personal_records()
        app.write_user_profile()
        app.save()

        if sys.platform == "win32":
            os.startfile(filename)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", filename])
        else:
            subprocess.Popen(["xdg-open", filename])
    except ValueError as ve:
        app.close()
        print(f"Data Error: {ve}")
        sys.exit(1)
    except Exception as e:
        app.close()
        print(f"Error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Iron Log - Strength Tracker")
    parser.add_argument("--cli", action="store_true", help="Run in CLI mode")
    parser.add_argument("--reconfigure", action="store_true", help="[CLI Only] Prompt to reconfigure paths")
    cli_args = parser.parse_args()

    if cli_args.cli:
        run_cli(cli_args)
    else:
        run_gui()