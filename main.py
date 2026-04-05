#!/usr/bin/env python3
"""
Muse 2014 EEG Headband Streaming Client

Streams EEG data from a Muse 2014 headband via Bluetooth to LSL (Lab Streaming Layer).

Usage:
    python main.py [--address <bt_addr>] [--keep-alive-interval <seconds>]

Options:
    --address <bt_addr>       Bluetooth MAC address of Muse device (otherwise it will auto-discover)
    --keep-alive-interval     Interval in seconds for keep-alive messages (default: 5)
    -h, --help                Show this help message
"""

import socket
import time
import threading
import mne_lsl.lsl
import struct
import numpy as np
import argparse
import sys

MUSE_ADDR = None
MUSE_CHANNEL = 1
sock = None
keep_alive_active = False

# The gain of the Muse's Analog Front End (AFE)
# Used to scale EEG readings into microvolts
# Will be updated based on what the Muse sends back during the setup stage
AFE_GAIN = 1961.0

# Helper function for int conversion
def to_signed_10bit_int(val):
	if val & 0x200:
		return val - 0x400
	return val


# Send a Bluetooth serial command to the Muse
def send_command(sock, cmd, expect_response=True):
	try:
		sock.send(f"{cmd}\r\n".encode())

		if expect_response:
			time.sleep(0.5)
			response = sock.recv(4096).decode("utf-8", errors="ignore").strip()
			print(f"← {response}")
			return response
		else:
			time.sleep(0.2)
			return ""

	except socket.timeout:
		if expect_response:
			print("Response timed out waiting for command from the headband")
		return ""
	except Exception as err:
		print(f"An error occurred while attempting to send a command to the headband: {err}")
		return ""


# The Muse requires that we send it a "k" every so often while streaming is active
# If it doesn't receive a "k" in a 10s interval, it will stop streaming and disconnect
def keep_alive_thread(sock, interval=5):
	global keep_alive_active

	while keep_alive_active:
		try:
			send_command(sock, "k", expect_response=False)
		except Exception:
			break

		for _ in range(interval * 10):
			if not keep_alive_active:
				break
			time.sleep(0.1)


# Initial connection function
def connect(addr, channel):
	print(f"Connecting to Muse 2014 at {addr}")
	print("=" * 50)

	# Open a Bluetooth serial communication connection with the headband
	sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
	try:
		sock.connect((addr, channel))
	except socket.timeout:
		print("\nERROR: Connection timed out.")
		print("Make sure:")
		print("  - The Muse headband is turned on and in pairing mode")
		print("  - The Bluetooth address is correct")
		print("  - The device is within range")
		print("\nIf the issue persists, try running: bluetoothctl pair <address>")
		sys.exit(1)
	except OSError as e:
		print(f"\nERROR: Failed to connect to Muse headband: {e}")
		print("Make sure the device is paired with your computer.")
		sys.exit(1)

	sock.settimeout(5.0)
	time.sleep(1)

	# Send the headband an "h" to stop it from streaming, if a stream was active for whatever reason
	send_command(sock, "h", expect_response=False)
	time.sleep(1)

	# Sanity check, the Muse should send back its version string which should contain text something like:
	# MUSE APP HW-21.0 FW-7.8.0 BL-7.2.10 FW_BUILD-56 FW_TARGET_HW-7.0 FW_TYPE-consumer PROTO-2
	print("Version handshake...")
	response = send_command(sock, "v 2")

	if response and "PROTO-2" in response:
		print("Protocol confirmed!")
	else:
		print(f"Unexpected version handshake! {response}")

	# According to the docs, "Some platforms need specific bluetooth handling"
	# Not really sure what this does, but the enum is as follows
	# iOS = 1, Android = 2, Windows = 3, Mac = 4, Linux = 5
	# Setting to Linux by default
	print("Setting platform...")
	send_command(sock, "r 5", expect_response=False)

	# The "AD" preset is what we want, as it sends uncompressed EEG data at 500Hz as well as accelerometer data at 50Z and battery data at 0.1Hz
	# https://web.archive.org/web/20191222212100/https://sites.google.com/a/interaxon.ca/muse-developer-site/museio/presets
	print("Loading preset...")
	send_command(sock, "% AD", expect_response=False)

	# The ? command should request some basic details back from the headband
	# This is mostly just a sanity check, although it will give us the correct AFE_GAIN value when the response comes back
	# https://web.archive.org/web/20191222212727/https://sites.google.com/a/interaxon.ca/muse-developer-site/muse-communication-protocol/status-output
	print("Requesting status...")
	send_command(sock, "?", expect_response=False)

	time.sleep(2)

	# Just print out the status response that came back from the headband for reference and to confirm the connection is working
	status_data = sock.recv(8192).decode("utf-8", errors="ignore")
	print("\n📋 STATUS RESPONSE:")
	print("=" * 50)
	print(status_data)
	print("=" * 50)

	for line in status_data.splitlines():
		if "afe_gain:" in line:
			try:
				AFE_GAIN = float(line.split(":")[1].strip())
				print(f"Parsed AFE_GAIN: {AFE_GAIN}")
			except (IndexError, ValueError):
				print("Could not parse afe_gain from status response, using default.")

	print("=" * 50)

	return sock


# Given the raw Bluetooth serial stream, extract the actual data packets
def parse_packets(data):
	packets = []
	i = 0
	n = len(data)

	while i < n:
		# Skip sync packets
		if i + 4 <= n and data[i : i + 4] == b"\xff\xff\xaa\x55":
			i += 4
			continue

		# Check current byte for packet type
		current_byte = data[i] if i < n else None

		# Currently we're just handling uncompressed EEG, accelerometer, and battery packets
		# The presumption is we're on preset AD, so these are the only relevant packets we should be getting
		if current_byte == 0xE0:
			length = 9

			if i + length <= n:
				packets.append(("UNCOMPRESSED_EEG", data[i : i + length], i))
				i += length
			else:
				break

		elif current_byte == 0xA0:
			length = 5

			if i + length <= n:
				packets.append(("ACCELEROMETER", data[i : i + length], i))
				i += length
			else:
				break

		elif current_byte == 0xB0:
			length = 9

			if i + length <= n:
				packets.append(("BATTERY", data[i : i + length], i))
				i += length
			else:
				break

		else:
			# Unknown/ignored packet type, skip one byte and continue
			i += 1

	return packets, i


def decode_battery_packet(packet_data):
	# Unpack 4 uint16 values (big-endian)
	values = struct.unpack(">HHHH", packet_data[1:])

	# Percentage * 100
	percentage = values[0] / 100.0
	# Millivolts from fuel gauge
	fuel_gauge_mv = values[1]
	# Millivolts from ADC
	adc_mv = values[2]
	# Temperature in Celsius
	temperature = values[3]

	return {
		"percentage": percentage,
		"fuel_gauge_mv": fuel_gauge_mv,
		"adc_mv": adc_mv,
		"temperature": temperature,
	}


def decode_uncompressed_eeg_packet(packet_data):
	raw_channels = struct.unpack(">HHHH", packet_data[1:])

	# Scale each channel from raw EEG into microvolts
	microvolts = [
		# Because we're dealing with 16-bit integers (using preset AD)
		(val / 65535)
		*
		# Multiply by the logic voltage level of the Muse (unsure if we should be using the actual voltage level of the battery from the status response or not)
		3.3
		*
		# The AFE_GAIN factors into this here, and the million is because these are microvolts we're dealing with
		(1 / AFE_GAIN * 1_000_000)
		*
		# This is a bit bizarre, but the values weren't making sense until this was added
		# 24552 is the highest (known) value the raw EEG can be, so this factor ensures the values are being mapped to their relevant range
		(65535 / 24552)
		for val in raw_channels
	]

	return microvolts


def decode_accelerometer_packet(packet_data):
	"""
	Layout (little-endian 32-bit word):

	bits 0-9   : X (10-bit signed)
	bits 10-19 : Y (10-bit signed)
	bits 20-29 : Z (10-bit signed)
	bits 30-31 : unused
	"""

	payload = packet_data[1:]
	word = int.from_bytes(payload, byteorder="little")

	x = word & 0x3FF
	y = (word >> 10) & 0x3FF
	z = (word >> 20) & 0x3FF

	x = to_signed_10bit_int(x)
	y = to_signed_10bit_int(y)
	z = to_signed_10bit_int(z)

	# Conversion so the values match the expected format (appears to be necessary when comparing against known good samples)
	scale = 1000.0 / 1024.0 * 4

	return (
		x * scale,
		y * scale,
		z * scale,
	)


# The data streaming function that takes data from the headband and pipes it into a format consumable by LSL
# Inspired by https://github.com/DominiqueMakowski/MuseLSL2/blob/main/MuseLSL2/stream.py
def stream_data(sock, keep_alive_interval=5):
	global keep_alive_active

	# Send an "s" to initialize the data stream
	print("Starting data stream...")
	send_command(sock, "s", expect_response=False)
	time.sleep(1)

	# Start keep-alive thread to send the "s" periodically
	keep_alive_active = True
	keep_alive_thread_obj = threading.Thread(
		target=keep_alive_thread, args=(sock, keep_alive_interval), daemon=True
	)
	keep_alive_thread_obj.start()

	# Create LSL outlets for EEG and accelerometer data
	eeg_info = mne_lsl.lsl.StreamInfo(
		"Muse 2014 (MU-01)",
		stype="EEG",
		n_channels=4,
		sfreq=500,
		dtype="float32",
		source_id=f"Muse_2014_{MUSE_ADDR}",
	)

	eeg_info.desc.append_child_value("manufacturer", "Muse (Interaxon Inc.)")
	eeg_info.set_channel_names(["TP9", "FP1", "FP2", "TP10"])
	eeg_info.set_channel_types(["eeg"] * 4)
	eeg_info.set_channel_units("microvolts")

	eeg_outlet = mne_lsl.lsl.StreamOutlet(eeg_info, chunk_size=6)

	acc_info = mne_lsl.lsl.StreamInfo(
		"Muse 2014 (MU-01) - Accelerometer",
		stype="ACC",
		n_channels=3,
		sfreq=50,
		dtype="float32",
		source_id=f"Muse_2014_{MUSE_ADDR}_ACC",
	)

	acc_info.desc.append_child_value("manufacturer", "Muse (Interaxon Inc.)")
	acc_info.set_channel_names(["ACC_X", "ACC_Y", "ACC_Z"])
	acc_info.set_channel_types(["accelerometer"] * 3)
	acc_info.set_channel_units("g")

	acc_outlet = mne_lsl.lsl.StreamOutlet(acc_info, chunk_size=1)

	# Initialize buffers for data streaming
	eeg_buffer = []
	acc_buffer = []
	eeg_timestamps = []
	acc_timestamps = []
	data_buffer = b""

	print("Streaming data... Press Ctrl+C to stop.")

	# The main streaming loop
	try:
		while keep_alive_active:
			try:
				# Read data from socket
				data = sock.recv(4096)
				if not data:
					print("No data received, connection might be lost.")
					break

				# Add new data to buffer
				data_buffer += data

				# Parse packets from buffer
				packets, bytes_processed = parse_packets(data_buffer)

				# Keep unprocessed data in buffer
				data_buffer = data_buffer[bytes_processed:]

				# Process each packet
				for packet_type, packet_data, _ in packets:
					timestamp = time.time()

					if packet_type == "UNCOMPRESSED_EEG":
						eeg_sample = decode_uncompressed_eeg_packet(packet_data)
						eeg_buffer.append(eeg_sample)
						eeg_timestamps.append(timestamp)

					if len(eeg_buffer) >= 6:
						# Shape should be (n_samples, n_channels) = (6, 4)
						chunk_data = np.array(eeg_buffer, dtype=np.float32)
						eeg_outlet.push_chunk(chunk_data, eeg_timestamps[-1])
						eeg_buffer = []
						eeg_timestamps = []

					elif packet_type == "ACCELEROMETER":
						acc_sample = decode_accelerometer_packet(packet_data)
						acc_buffer.append(acc_sample)
						acc_timestamps.append(timestamp)

						# Send ACC data
						if acc_buffer:
							acc_outlet.push_sample(
								np.array(acc_sample, dtype=np.float32), timestamp
							)
							acc_buffer = []
							acc_timestamps = []

					# Print battery packets to the console as they arrive
					elif packet_type == "BATTERY":
						battery_data = decode_battery_packet(packet_data)
						print(f"Battery: {battery_data['percentage']:.1f}%, Temp: {battery_data['temperature']}°C")

			except socket.timeout:
				continue
			except Exception as e:
				print(f"Error processing data: {e}")
				break

	except KeyboardInterrupt:
		print("\nStreaming stopped by user.")
	finally:
		keep_alive_active = False
		if keep_alive_thread_obj.is_alive():
			keep_alive_thread_obj.join(timeout=2)


def main():
	global keep_alive_active

	parser = argparse.ArgumentParser(
		description="Stream EEG data from Muse 2014 headband to LSL",
		epilog="Example: python main.py --address 00:11:22:33:44:55 --keep-alive-interval 10",
	)

	parser.add_argument(
		"--address",
		type=str,
		default=None,
		help="Bluetooth MAC address of Muse device (if not provided, will auto-discover)",
	)

	parser.add_argument(
		"--keep-alive-interval",
		type=int,
		default=5,
		help="Interval in seconds for keep-alive messages (default: 5)",
	)

	args = parser.parse_args()

	print("=" * 50)
	print("Muse 2014 EEG Streaming Client")
	print("=" * 50)

	sock = None

	device_addr = args.address
	if device_addr is None:
		print("ERROR: Please specify your Muse device's MAC address\nExample: python main.py --address '00:11:22:33:44:55'")
		sys.exit(1)

	try:
		# Connect to the headband and return the Bluetooth serial communication socket
		sock = connect(device_addr, MUSE_CHANNEL)

		# Start streaming data, sending a keep-alive every 5 seconds
		stream_data(sock, keep_alive_interval=args.keep_alive_interval)

	except KeyboardInterrupt:
		print("\nCTRL+C detected.")
	finally:
		# Clean up the connection
		if sock:
			print("\nStopping stream...")
			keep_alive_active = False
			try:
				send_command(sock, "h", expect_response=False)
			except Exception:
				# Ignore errors here, just send an "h" if we can
				pass
			time.sleep(0.5)
			sock.close()
			print("Connection closed.")


if __name__ == "__main__":
	main()
