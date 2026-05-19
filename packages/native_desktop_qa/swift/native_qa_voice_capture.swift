#!/usr/bin/env swift
import AVFAudio
import Foundation

final class JsonEmitter {
    private let lock = NSLock()

    func emit(_ type: String, _ title: String, _ detail: String = "", payload: [String: Any] = [:]) {
        let event: [String: Any] = [
            "type": type,
            "title": title,
            "detail": detail,
            "payload": payload,
            "created_at": ISO8601DateFormatter().string(from: Date()),
        ]
        guard JSONSerialization.isValidJSONObject(event),
              let data = try? JSONSerialization.data(withJSONObject: event, options: []),
              let line = String(data: data, encoding: .utf8) else {
            return
        }
        lock.lock()
        defer { lock.unlock() }
        FileHandle.standardOutput.write((line + "\n").data(using: .utf8)!)
    }
}

final class NativeQAVoiceCapture {
    private let emitter = JsonEmitter()
    private let audioQueue = DispatchQueue(label: "liveassist.qa-voice-capture")
    private var engine: AVAudioEngine?
    private var pcmFile: FileHandle?
    private var lastLevelAt = Date.distantPast
    private let outputRate = 16_000.0

    func handle(_ command: [String: Any]) {
        let type = command["type"] as? String ?? ""
        switch type {
        case "start":
            start(path: command["path"] as? String ?? "")
        case "stop":
            stop(reason: command["reason"] as? String ?? "manual")
        case "ping":
            emitter.emit("qa_voice_capture", "Native QA voice capture ready")
        case "exit":
            stop(reason: "exit")
            Foundation.exit(0)
        default:
            emitter.emit("qa_voice_warning", "Unknown QA voice command", type)
        }
    }

    private func start(path: String) {
        audioQueue.async {
            self.stopLocked(reason: "restart")
            guard !path.isEmpty else {
                self.emitter.emit("qa_voice_error", "QA voice capture missing output path")
                return
            }

            let engine = AVAudioEngine()
            let inputNode = engine.inputNode

            do {
                try inputNode.setVoiceProcessingEnabled(true)
                inputNode.isVoiceProcessingBypassed = false
                inputNode.isVoiceProcessingAGCEnabled = true
            } catch {
                self.emitter.emit("qa_voice_error", "Unable to enable native QA voice processing", "\(error)")
                return
            }

            let fileUrl = URL(fileURLWithPath: path)
            FileManager.default.createFile(atPath: fileUrl.path, contents: nil)
            guard let handle = try? FileHandle(forWritingTo: fileUrl) else {
                self.emitter.emit("qa_voice_error", "Unable to open QA voice output", path)
                return
            }
            self.pcmFile = handle

            let inputFormat = inputNode.outputFormat(forBus: 0)
            inputNode.installTap(onBus: 0, bufferSize: 1024, format: inputFormat) { [weak self] buffer, _ in
                self?.handleInput(buffer)
            }

            do {
                try engine.start()
            } catch {
                inputNode.removeTap(onBus: 0)
                try? handle.close()
                self.pcmFile = nil
                self.emitter.emit("qa_voice_error", "Native QA voice engine failed to start", "\(error)")
                return
            }

            self.engine = engine
            self.lastLevelAt = Date.distantPast
            self.emitter.emit(
                "qa_voice_started",
                "Native QA voice processing active",
                "Recording voice-processed microphone audio for QA transcription.",
                payload: [
                    "path": path,
                    "input_sample_rate": inputFormat.sampleRate,
                    "input_channels": inputFormat.channelCount,
                    "output_sample_rate": self.outputRate,
                    "voice_processing_enabled": inputNode.isVoiceProcessingEnabled,
                    "agc_enabled": inputNode.isVoiceProcessingAGCEnabled,
                ]
            )
        }
    }

    private func stop(reason: String) {
        audioQueue.async {
            self.stopLocked(reason: reason)
        }
    }

    private func stopLocked(reason: String) {
        if let input = engine?.inputNode {
            input.removeTap(onBus: 0)
        }
        engine?.stop()
        try? pcmFile?.close()
        if engine != nil || pcmFile != nil {
            emitter.emit("qa_voice_stopped", "Native QA voice processing stopped", reason)
        }
        engine = nil
        pcmFile = nil
    }

    private func handleInput(_ buffer: AVAudioPCMBuffer) {
        guard let channelData = buffer.floatChannelData, buffer.frameLength > 0 else {
            return
        }
        let frameCount = Int(buffer.frameLength)
        let sampleRate = buffer.format.sampleRate
        if sampleRate <= 0 {
            return
        }
        let source = channelData[0]
        let outputFrames = max(1, Int(Double(frameCount) * outputRate / sampleRate))
        var pcm = Data(capacity: outputFrames * MemoryLayout<Int16>.size)
        var sumSquares = 0.0
        var peak = 0.0
        let step = sampleRate / outputRate

        for index in 0..<outputFrames {
            let sourceIndex = min(frameCount - 1, Int(Double(index) * step))
            let sample = max(-1.0, min(1.0, Double(source[sourceIndex])))
            let absSample = abs(sample)
            peak = max(peak, absSample)
            sumSquares += sample * sample
            var intSample = Int16(sample < 0 ? sample * 32768.0 : sample * 32767.0).littleEndian
            withUnsafeBytes(of: &intSample) { bytes in
                pcm.append(contentsOf: bytes)
            }
        }

        pcmFile?.write(pcm)
        emitLevelIfNeeded(rms: sqrt(sumSquares / Double(max(1, outputFrames))), peak: peak)
    }

    private func emitLevelIfNeeded(rms: Double, peak: Double) {
        let now = Date()
        guard now.timeIntervalSince(lastLevelAt) >= 0.75 else { return }
        lastLevelAt = now
        let voice = rms >= 0.012 || peak >= 0.08
        emitter.emit(
            "qa_voice_level",
            "Native QA microphone level",
            voice ? "Voice detected" : "Listening for QA feedback",
            payload: [
                "level": min(100, Int(rms * 280.0)),
                "voice": voice,
                "rms": rms,
                "peak": peak,
            ]
        )
    }
}

let capture = NativeQAVoiceCapture()
let emitter = JsonEmitter()
emitter.emit("qa_voice_capture", "Native QA voice capture booted")
while let line = readLine(strippingNewline: true) {
    guard let data = line.data(using: .utf8) else { continue }
    do {
        if let command = try JSONSerialization.jsonObject(with: data, options: []) as? [String: Any] {
            capture.handle(command)
        }
    } catch {
        emitter.emit("qa_voice_warning", "Native QA voice command parse failed", "\(error)")
    }
}
capture.handle(["type": "stop", "reason": "stdin_closed"])
