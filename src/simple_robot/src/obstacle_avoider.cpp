#include <chrono>
#include <functional>
#include <memory>

#include <geometry_msgs/msg/twist.hpp>
#include <rclcpp/rclcpp.hpp>
#include <sensor_msgs/msg/laser_scan.hpp>

#include "simple_robot/obstacle_avoidance.hpp"

using namespace std::chrono_literals;

class ObstacleAvoider : public rclcpp::Node
{
public:
  ObstacleAvoider()
  : Node("obstacle_avoider")
  {
    publisher_ = create_publisher<geometry_msgs::msg::Twist>("cmd_vel", 10);
    subscription_ = create_subscription<sensor_msgs::msg::LaserScan>(
      "scan", rclcpp::SensorDataQoS(),
      std::bind(&ObstacleAvoider::on_scan, this, std::placeholders::_1));
    timer_ = create_wall_timer(100ms, std::bind(&ObstacleAvoider::publish_command, this));
    RCLCPP_INFO(get_logger(), "Waiting for laser scans before moving");
  }

private:
  void on_scan(const sensor_msgs::msg::LaserScan::SharedPtr scan)
  {
    motion_ = simple_robot::choose_motion(*scan);
    if (motion_ == simple_robot::Motion::stop) {
      RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 5000, "Laser scan has insufficient usable readings; stopping");
    }
    last_scan_ = std::chrono::steady_clock::now();
    received_scan_ = true;
  }

  void publish_command()
  {
    geometry_msgs::msg::Twist command;
    if (received_scan_ && std::chrono::steady_clock::now() - last_scan_ < 500ms) {
      switch (motion_) {
        case simple_robot::Motion::forward:
          command.linear.x = 0.20;
          break;
        case simple_robot::Motion::turn_left:
          command.angular.z = 0.65;
          break;
        case simple_robot::Motion::turn_right:
          command.angular.z = -0.65;
          break;
        case simple_robot::Motion::stop:
          break;
      }
    } else {
      RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 5000, "Laser scan unavailable or stale; stopping");
    }
    publisher_->publish(command);
  }

  rclcpp::Publisher<geometry_msgs::msg::Twist>::SharedPtr publisher_;
  rclcpp::Subscription<sensor_msgs::msg::LaserScan>::SharedPtr subscription_;
  rclcpp::TimerBase::SharedPtr timer_;
  simple_robot::Motion motion_ = simple_robot::Motion::stop;
  std::chrono::steady_clock::time_point last_scan_{};
  bool received_scan_ = false;
};

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  rclcpp::spin(std::make_shared<ObstacleAvoider>());
  rclcpp::shutdown();
  return 0;
}
