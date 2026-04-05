#!/usr/bin/env python3
"""
Real-time accelerometer viewer for Muse 2014 headband.

Usage:
	python accel_viewer.py [--name "Muse 2014 (MU-01)"]

Options:
	--name    Name of the LSL stream to connect to (default: "Muse 2014 (MU-01) - Accelerometer")
"""

import argparse
import sys
import numpy as np
import matplotlib.pyplot as plt
from mne_lsl.stream import StreamLSL


def main():
	parser = argparse.ArgumentParser(
		description="Real-time accelerometer viewer for Muse 2014"
	)

	parser.add_argument(
		"--name",
		type=str,
		default="Muse 2014 (MU-01) - Accelerometer",
		help="Name of the LSL stream to connect to (default: Muse 2014 (MU-01) - Accelerometer)",
	)

	args = parser.parse_args()

	print(f"Searching for stream: {args.name}...")

	try:
		stream = StreamLSL(bufsize=5, name=args.name).connect()
	except RuntimeError:
		print(f"Error: Could not find stream '{args.name}'")
		print("Make sure the Muse headband is connected and the LSL streaming script is running.")
		sys.exit(1)

	print(f"Connected to {stream.name}")

	channel_names = ["ACC_X", "ACC_Y", "ACC_Z"]
	n_channels = len(channel_names)

	# Default Y-axis limits for each channel based on some tests of what looked best; adjust as needed
	default_ylims = [
		[-2560, 2695],
		[-2265, 3280],
		[-2185, 3245],
	]

	fig, axes = plt.subplots(n_channels, 1, figsize=(10, 8), sharex=True)
	plt.get_current_fig_manager().set_window_title("Muse 2014 Accelerometer Viewer")
	fig.suptitle(f"Accelerometer Viewer - {stream.name}", fontsize=12)

	lines = []
	mean_texts = []
	for i, (ax, ch) in enumerate(zip(axes, channel_names)):
		(line,) = ax.plot([], [], lw=1, color="steelblue")
		lines.append(line)
		ax.set_ylabel(ch, fontsize=10)
		ax.set_ylim(default_ylims[i])
		ax.grid(True, alpha=0.3)

		mean_text = ax.text(
			0.02,
			0.95,
			"",
			transform=ax.transAxes,
			fontsize=9,
			verticalalignment="top",
			bbox=dict(boxstyle="round", facecolor="wheat", alpha=0.5),
		)
		mean_texts.append(mean_text)

	axes[-1].set_xlabel("Time (s)", fontsize=10)
	plt.tight_layout()

	window = 2.0

	print("Viewing accelerometer stream... Press CTRL+C to stop.")

	running = True

	def on_close(event):
		nonlocal running
		running = False

	fig.canvas.mpl_connect("close_event", on_close)

	try:
		while running:
			data, ts = stream.get_data(winsize=window, picks=channel_names)

			if ts.size > 0:
				for i, line in enumerate(lines):
					line.set_data(ts, data[i])
					mean_texts[i].set_text(f"Mean: {np.mean(data[i]):.3f}")

				axes[-1].set_xlim(ts[0], ts[-1])

			plt.pause(0.05)

	except KeyboardInterrupt:
		print("\nStopping viewer...")
	finally:
		stream.disconnect()
		plt.close()


if __name__ == "__main__":
	main()
