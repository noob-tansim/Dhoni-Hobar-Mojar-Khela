# Networking Lab Project

**Please fill out the form by December 7, 11:59 PM.**

## Project overview

For this lab project, you will work in **pairs**. You can use either **Java or Python** for the implementation.

The goal is to design and develop a working networked application in which multiple devices communicate over a real local area network (LAN) or Wi-Fi network.

## Suggested project directions

### Multiplayer LAN Games

Games that allow multiple players to interact in real time over a local network.

### Collaborative and Utility Applications

Applications that enable multiple users to share resources, collaborate, or perform tasks over a network.

### Networking Tools and Custom Servers

Tools or services that demonstrate networking concepts through custom server-client implementations.

## Unacceptable project types

- Standard web or mobile applications built using high-level frameworks such as Django, Flask, Spring Boot, React, or Firebase.
- Basic one-to-one text chat applications.
- Direct copies or minor modifications of individual lab assignments.

## Technical requirements

Every project must satisfy **all six** of the following technical requirements.

### 1. Use Real Sockets (No High-Level Frameworks)

Implement the networking layer using standard TCP or UDP sockets (e.g., `Socket`/`ServerSocket` in Java or the `socket` module in Python). Do not use web frameworks or external libraries that abstract away or handle the core networking logic.

### 2. Operate Over a Real Network (Not Just Localhost)

Both the server and client must support configurable IP addresses and port numbers, allowing them to run on separate laptops connected to the same Wi-Fi or LAN. Hardcoding `127.0.0.1` or restricting communication to localhost is not permitted.

### 3. Support Multiple Simultaneous Clients

The server must be capable of handling at least 3–5 concurrent clients without blocking the entire server or interrupting communication with other clients. Use multithreading or asynchronous I/O to achieve concurrent client handling.

### 4. Define a Clear Application-Level Protocol

Establish a structured message or command format that both the client and server can consistently interpret and process.

### 5. Implement at Least One Reliability or Control Mechanism

Your application must incorporate at least one mechanism to handle network-related issues or improve communication reliability and control.

### 6. Implement Real-Time Console Logging

Both the server and each client must display clear, timestamped console logs of relevant network activities. Logs should make it possible to monitor and understand the application's network activity while it is running.
