import Foundation

/// Photo times are the wall clock where the photo was taken, written with a
/// UTC marker that means nothing. So dates are read off the string and never
/// converted to the phone's time zone.
nonisolated enum WallClock {
    /// "YYYY-MM-DD", or nil for an undated or unreadable value.
    static func dayKey(_ text: String?) -> String? {
        guard let text, text.count >= 10 else { return nil }
        let key = String(text.prefix(10))
        let parts = key.split(separator: "-", omittingEmptySubsequences: false)
        guard parts.count == 3, parts[0].count == 4, parts[1].count == 2, parts[2].count == 2,
              parts.allSatisfy({ $0.allSatisfy(\.isNumber) }),
              let month = Int(parts[1]), (1...12).contains(month),
              let day = Int(parts[2]), (1...31).contains(day) else { return nil }
        return key
    }

    private static func calendar() -> Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .gmt
        return calendar
    }

    /// The wall clock as a Date in GMT, for formatting in GMT.
    static func date(_ text: String?) -> Date? {
        guard let day = dayKey(text), let text else { return nil }
        let numbers = day.split(separator: "-").compactMap { Int($0) }
        var parts = DateComponents(year: numbers[0], month: numbers[1], day: numbers[2])
        let time = text.dropFirst(11).prefix(8).split(separator: ":").compactMap { Int($0) }
        if time.count == 3 { (parts.hour, parts.minute, parts.second) = (time[0], time[1], time[2]) }
        return calendar().date(from: parts)
    }

    private static func style(_ base: Date.FormatStyle) -> Date.FormatStyle {
        var style = base
        style.timeZone = .gmt
        return style
    }

    static func format(_ text: String?, _ base: Date.FormatStyle) -> String? {
        date(text).map { $0.formatted(style(base)) }
    }

    static func day(_ text: String?) -> String? {
        format(text, .dateTime.month(.abbreviated).day().year())
    }

    static func range(_ start: String?, _ end: String?) -> String {
        guard let first = date(start) else { return "" }
        let last = date(end) ?? first
        var style = Date.IntervalFormatStyle(date: .abbreviated, time: .omitted)
        style.timeZone = .gmt
        if dayKey(start) == dayKey(end) || last <= first { return day(start) ?? "" }
        return (first..<last).formatted(style)
    }

    static func monthName(_ month: Int) -> String {
        let names = Calendar.current.standaloneMonthSymbols
        return (1...names.count).contains(month) ? names[month - 1] : String(month)
    }
}

nonisolated func formatDuration(_ seconds: Double?) -> String? {
    guard let seconds, seconds.isFinite, seconds >= 0 else { return nil }
    let total = Int(seconds.rounded())
    let (hours, minutes, secs) = (total / 3600, total % 3600 / 60, total % 60)
    return hours > 0
        ? String(format: "%d:%02d:%02d", hours, minutes, secs)
        : String(format: "%d:%02d", minutes, secs)
}
