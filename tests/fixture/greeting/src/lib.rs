pub fn greet(count: u32) -> String {
    let mut buffer = itoa::Buffer::new();
    format!("{} {}", include_str!("../data/name.txt").trim(), buffer.format(count))
}
