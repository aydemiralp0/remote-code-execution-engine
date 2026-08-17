import docker

client = docker.from_env()

print("connected Docker Engine .SandBox is preparing")

test_code = "print('Hello I am the SandBox ')"


try:
    print("code is executing" + "-"*40)


    outcome = client.containers.run(
        "python:3.9-slim",
        command=["python","-c",test_code],
        remove=True,
        mem_limit="128m"
    )

    print(outcome.decode("utf-8"))
    print("-"*40 + "\n The process is complete, the box has been destroyed.")

except Exception as e:
    print(f"Error {e}")
